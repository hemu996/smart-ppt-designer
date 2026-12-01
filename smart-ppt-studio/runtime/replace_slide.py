"""Apply one rebuilt native slide to a new copy of a smart-ppt-designer deck."""

import argparse
import errno
import json
import os
import posixpath as opc
import re
import shutil
import tempfile
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import quote, unquote
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PACKAGE_RELS = "{http://schemas.openxmlformats.org/package/2006/relationships}"
CT = "{http://schemas.openxmlformats.org/package/2006/content-types}"
TYPES = "[Content_Types].xml"
PRESENTATION = "ppt/presentation.xml"
CLONE_PREFIXES = ("ppt/media/", "ppt/charts/", "ppt/embeddings/", "ppt/diagrams/")


def load_plan(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def selected_slides(plan, candidate):
    matches = [item["slides"] for item in plan["candidates"] if item["candidate_id"] == candidate]
    if len(matches) != 1 or not isinstance(matches[0], list):
        raise ValueError(f"页面计划须包含唯一的方案 {candidate}。")
    return matches[0]


def check_plans(before, after, candidate, page):
    original, revised = load_plan(before), load_plan(after)
    a, b = selected_slides(original, candidate), selected_slides(revised, candidate)
    if len(a) != len(b) or not 1 <= page <= len(a):
        raise ValueError("页数必须保持一致，且目标页必须存在。")
    old, new = a[page - 1], b[page - 1]
    for field in ("slide_id", "slide_type", "section_name", "layout_template"):
        if old.get(field) != new.get(field):
            raise ValueError(f"单页修订须保留原页的 {field}。")
    if old == new:
        raise ValueError("目标页的计划没有变化。")
    b[page - 1] = old
    if original != revised:
        raise ValueError("目标页之外的计划内容发生了变化。请只修改这一页。")
    return len(a)


def rels_name(part):
    directory, name = opc.split(part)
    return opc.join(directory, "_rels", name + ".rels")


def xml(root):
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def resolve_target(part, target):
    value = unquote(target)
    full = value.lstrip("/") if value.startswith("/") else opc.join(opc.dirname(part), value)
    full = opc.normpath(full)
    if full.startswith("../") or full in ("..", "."):
        raise ValueError("PPTX 部件关系无效。")
    return full


def relationships(archive, part):
    try:
        return ET.fromstring(archive.read(rels_name(part)))
    except KeyError:
        return ET.Element(PACKAGE_RELS + "Relationships")


def rel_kind(edge):
    return edge.attrib["Type"].rsplit("/", 1)[-1]


def related(archive, part, kind):
    matches = [resolve_target(part, edge.attrib["Target"]) for edge in relationships(archive, part)
               if rel_kind(edge) == kind and edge.get("TargetMode") != "External"]
    if len(matches) > 1:
        raise ValueError(f"发现多个 {kind} 关系，无法安全替换。")
    return matches[0] if matches else None


def deck_structure(archive):
    pres = ET.fromstring(archive.read(PRESENTATION))
    refs = {e.attrib["Id"]: e.attrib["Target"] for e in relationships(archive, PRESENTATION)}
    pages = [resolve_target(PRESENTATION, refs[node.attrib[R + "id"]])
             for node in pres.findall(f"{P}sldIdLst/{P}sldId")]
    if len(pages) != len(set(pages)):
        raise ValueError("此文稿存在重复引用的幻灯片。")
    return pages, pres.find(P + "sldSz").attrib


class SlideReplacement:
    def __init__(self, base, donor, original_pages, replacement_pages, page):
        self.base, self.donor = base, donor
        self.base_names = set(base.namelist())
        self.names = self.base_names.copy()
        self.edits = {}
        self.mapping = dict(zip(replacement_pages, original_pages))
        self.destination = original_pages[page - 1]
        self.source = replacement_pages[page - 1]
        self.output_types = ET.fromstring(base.read(TYPES))
        donor_types = ET.fromstring(donor.read(TYPES))
        self.donor_overrides = {node.attrib["PartName"]: node.attrib["ContentType"]
                                for node in donor_types.findall(CT + "Override")}
        self.donor_defaults = {node.attrib["Extension"]: node.attrib["ContentType"]
                               for node in donor_types.findall(CT + "Default")}
        self.base_defaults = {node.attrib["Extension"]: node.attrib["ContentType"]
                              for node in self.output_types.findall(CT + "Default")}
        self.original_layout = related(base, self.destination, "slideLayout")
        self.replacement_layout = related(donor, self.source, "slideLayout")
        if (not self.original_layout or not self.replacement_layout
                or base.read(self.original_layout) != donor.read(self.replacement_layout)):
            raise ValueError("新旧页的版式定义不同。请使用原视觉系统和版式重建。")
        self.original_notes = related(base, self.destination, "notesSlide")
        self.replacement_notes = related(donor, self.source, "notesSlide")
        if bool(self.original_notes) != bool(self.replacement_notes):
            raise ValueError("新旧页的备注部件不一致。请用对应的原页面计划重建。")
        if self.original_notes:
            if any(part != self.destination and related(base, part, "notesSlide") == self.original_notes
                   for part in original_pages):
                raise ValueError("该备注被多个页面共用，无法安全替换。")
            self.notes_master = related(base, self.original_notes, "notesMaster")

    def edit(self):
        if self.original_notes:
            self.mapping[self.replacement_notes] = self.original_notes
            self.copy_part(self.replacement_notes, self.original_notes)
        self.copy_part(self.source, self.destination)
        removed = self.unused_original_assets()
        for override in self.output_types.findall(CT + "Override"):
            if override.attrib["PartName"].lstrip("/") in removed:
                self.output_types.remove(override)
        self.edits[TYPES] = xml(self.output_types)
        return self.edits, removed | {rels_name(part) for part in removed}

    def unused_original_assets(self):
        def linked_assets(owner, rels):
            return {target for edge in rels if edge.get("TargetMode") != "External"
                    if (target := resolve_target(owner, edge.attrib["Target"])).startswith(CLONE_PREFIXES)}

        candidates = set()
        original_parts = [part for part in (self.destination, self.original_notes) if part]
        while original_parts:
            part = original_parts.pop()
            for asset in linked_assets(part, relationships(self.base, part)) - candidates:
                candidates.add(asset)
                original_parts.append(asset)

        incoming = {part: set() for part in candidates}
        for rels in (name for name in self.names | self.edits.keys() if name.endswith(".rels")):
            parent, name = opc.split(rels)
            if opc.basename(parent) != "_rels":
                continue
            owner = opc.join(opc.dirname(parent), name[:-5])
            data = self.edits[rels] if rels in self.edits else self.base.read(rels)
            for target in linked_assets(owner, ET.fromstring(data)) & candidates:
                incoming[target].add(owner)
        removed = set()
        while True:
            unused = {asset for asset, owners in incoming.items() if owners <= removed} - removed
            if not unused:
                return removed
            removed.update(unused)

    def copy_part(self, part, dest):
        self.edits[dest] = self.donor.read(part)
        rels = relationships(self.donor, part)
        for edge in rels:
            if edge.get("TargetMode") == "External":
                continue
            kind = rel_kind(edge)
            target = resolve_target(part, edge.attrib["Target"])
            if kind == "slideLayout" and part == self.source:
                dest_target = self.original_layout
            elif kind == "notesMaster" and part == self.replacement_notes and self.notes_master:
                dest_target = self.notes_master
            elif target in self.mapping:
                dest_target = self.mapping[target]
            else:
                dest_target = self.clone_asset(target)
            edge.set("Target", quote(opc.relpath(dest_target, opc.dirname(dest)), safe="/"))
        if len(rels) or rels_name(dest) in self.names:
            self.edits[rels_name(dest)] = xml(rels)

    def clone_asset(self, target):
        if not target.startswith(CLONE_PREFIXES):
            raise ValueError(f"这一页引用了暂不支持的部件：{target}。")
        directory, name = opc.split(target)
        if (target in self.base_names and rels_name(target) not in self.base_names
                and not len(relationships(self.donor, target))
                and self.base.read(target) == self.donor.read(target)):
            self.mapping[target] = target
            return target
        ext = opc.splitext(name)[1].lstrip(".")
        mime = self.donor_overrides.get("/" + target) or self.donor_defaults.get(ext)
        if not mime:
            raise ValueError(f"无法识别部件类型：{name}。")
        # The detector expects native chart filenames of the form chartN.xml.
        if directory == "ppt/charts" and re.fullmatch(r"chart\d+\.xml", name):
            number = 1
            while f"ppt/charts/chart{number}.xml" in self.names:
                number += 1
            dest = f"ppt/charts/chart{number}.xml"
        else:
            dest = opc.join(directory, "spps-" + uuid.uuid4().hex + "-" + name)
        self.names.add(dest)
        self.mapping[target] = dest
        if self.base_defaults.get(ext) != mime:
            ET.SubElement(self.output_types, CT + "Override", PartName="/" + dest, ContentType=mime)
        self.copy_part(target, dest)
        return dest


def write_copy(base, output, changes, removed):
    if output.exists():
        raise ValueError("目标文件已存在，请选择不同的输出文件。")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix=".spps-", suffix=".pptx", dir=output.parent, delete=False) as handle:
        temp = Path(handle.name)
    try:
        with ZipFile(temp, "w", ZIP_DEFLATED) as result:
            for name in base.namelist():
                if name not in removed:
                    result.writestr(name, changes.pop(name) if name in changes else base.read(name))
            for name, data in changes.items():
                result.writestr(name, data)
        try:
            # Publish a complete file atomically on filesystems with hard links.
            os.link(temp, output)
            return
        except OSError as exc:
            if exc.errno not in (errno.EPERM, errno.EACCES, errno.ENOTSUP, errno.ENOSYS):
                raise
        created = False
        try:
            with output.open("xb") as destination:
                created = True
                with temp.open("rb") as source:
                    shutil.copyfileobj(source, destination)
        except Exception:
            if created:
                output.unlink()
            raise
    finally:
        temp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("original", "rebuilt", "original-plan", "edited-plan", "out"):
        parser.add_argument("--" + key, required=True, type=Path)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--page", required=True, type=int)
    args = parser.parse_args()
    try:
        expected = check_plans(args.original_plan, args.edited_plan, args.candidate, args.page)
        with ZipFile(args.original) as base, ZipFile(args.rebuilt) as donor:
            source_pages, source_size = deck_structure(base)
            donor_pages, donor_size = deck_structure(donor)
            if len(source_pages) != expected or len(donor_pages) != expected or source_size != donor_size:
                raise ValueError("稿件页数或画布与原计划不一致。请选用计划对应的原生构建稿。")
            replacement = SlideReplacement(base, donor, source_pages, donor_pages, args.page)
            changes, removed = replacement.edit()
            write_copy(base, args.out, changes, removed)
    except (ValueError, OSError, BadZipFile, KeyError, TypeError, AttributeError, ET.ParseError) as exc:
        parser.exit(1, f"无法应用单页修订：{exc}\n")
    print(f"已另存第 {args.page} 页的修订稿：{args.out}")


if __name__ == "__main__":
    main()
