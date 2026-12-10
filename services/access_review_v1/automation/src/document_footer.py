"""Inclui a identificacao da geracao em todas as paginas do DOCX."""
from pathlib import Path
import zipfile
from lxml import etree as E

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
XML = "http://www.w3.org/XML/1998/namespace"

def add_generation_footer(path: Path, *, system=None, report=None, metadata=None) -> None:
    with zipfile.ZipFile(path) as source:
        entries = {name: source.read(name) for name in source.namelist()}
    document = E.fromstring(entries["word/document.xml"])
    rels = E.fromstring(entries["word/_rels/document.xml.rels"])
    if system:
        from document_layout import normalize_review_layout
        normalize_review_layout(document, system, report=report, relationships=rels, metadata=metadata)
    types = E.fromstring(entries["[Content_Types].xml"])
    if system:
        from document_layout import BRAND_PATH
        entries['word/media/grupo-gps.png'] = BRAND_PATH.read_bytes()
        if not any(item.get('Extension') == 'png' for item in types):
            E.SubElement(types, '{'+CT+'}Default', Extension='png', ContentType='image/png')
    part = "footerSentinelGenerated.xml"
    relation_id = "rIdSentinelGeneratedFooter"
    for relationship in list(rels):
        if relationship.get("Target") == part:
            rels.remove(relationship)
    used = {item.get("Id") for item in rels}
    while relation_id in used:
        relation_id += "_"
    E.SubElement(rels, "{" + REL + "}Relationship", Id=relation_id,
                 Type=R + "/footer", Target=part)
    for section in document.iter("{" + W + "}sectPr"):
        for reference in list(section.findall("{" + W + "}footerReference")):
            section.remove(reference)
        for kind in ("default", "first", "even"):
            reference = E.Element("{" + W + "}footerReference")
            reference.set("{" + W + "}type", kind)
            reference.set("{" + R + "}id", relation_id)
            section.insert(0, reference)
    footer = E.Element("{" + W + "}ftr", nsmap={"w": W})

    def paragraph():
        item = E.SubElement(footer, "{" + W + "}p")
        props = E.SubElement(item, "{" + W + "}pPr")
        E.SubElement(props, "{" + W + "}jc").set("{" + W + "}val", "center")
        spacing = E.SubElement(props, "{" + W + "}spacing")
        spacing.set("{" + W + "}after", "40")
        return item

    def text_run(parent, value):
        run = E.SubElement(parent, "{" + W + "}r")
        props = E.SubElement(run, "{" + W + "}rPr")
        fonts = E.SubElement(props, "{" + W + "}rFonts")
        fonts.set("{" + W + "}ascii", "Arial")
        fonts.set("{" + W + "}hAnsi", "Arial")
        E.SubElement(props, "{" + W + "}color").set("{" + W + "}val", "59666E")
        E.SubElement(props, "{" + W + "}sz").set("{" + W + "}val", "16")
        text = E.SubElement(run, "{" + W + "}t")
        if value[:1].isspace() or value[-1:].isspace():
            text.set("{" + XML + "}space", "preserve")
        text.text = value

    generated = paragraph()
    from document_layout import clean, date_text
    author = clean((metadata or {}).get('responsavel'))
    byline = 'Gerado por Sentinel' if author == 'Sentinel' else 'Gerado por ' + author + ' - Sentinel'
    text_run(generated, byline + ' - ' + date_text((metadata or {}).get('inicio')))
    pagination = paragraph()
    text_run(pagination, "Classificação: Restrita | Página ")
    for field, cached in (("PAGE", "1"), ("NUMPAGES", "—")):
        field_node = E.SubElement(pagination, "{" + W + "}fldSimple")
        field_node.set("{" + W + "}instr", field)
        text_run(field_node, cached)
        if field == "PAGE":
            text_run(pagination, " de ")
    if not any(item.get("PartName") == "/word/" + part for item in types):
        E.SubElement(types, "{" + CT + "}Override", PartName="/word/" + part,
            ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml")
    for name, node in (("word/document.xml", document),
                       ("word/_rels/document.xml.rels", rels),
                       ("[Content_Types].xml", types), ("word/" + part, footer)):
        entries[name] = E.tostring(node, encoding="UTF-8", xml_declaration=True)
    temporary = path.with_suffix(path.suffix + ".footer.tmp")
    with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as output:
        for name, payload in entries.items():
            output.writestr(name, payload)
    temporary.replace(path)
