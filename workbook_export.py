import io
import re
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree as XML
from zipfile import ZIP_DEFLATED, ZipFile


WORKBOOK_NAME = "1mind-places.xlsx"
WORKBOOK_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
TEMPLATE = Path(__file__).with_name("locations-template.xlsx")
SHEET = "xl/worksheets/sheet1.xml"
MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
OFFICE_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
XML.register_namespace("", MAIN)
XML.register_namespace("r", OFFICE_REL)


def element(name):
    return f"{{{MAIN}}}{name}"


def cell_text(value):
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "", str(value))[:32767]


def external_url(value):
    try:
        url = urlsplit(value)
        if url.scheme in ("https", "http") and url.hostname:
            return value
    except ValueError:
        pass
    return None


def lead_values(lead, niche, city):
    contacts = lead["contacts"]
    return (
        lead["name"], city, lead["address"], niche,
        "\n".join(contacts["mobile"]), "\n".join(contacts["telegram"]),
        "\n".join(contacts["whatsapp"]), lead["website"], lead["maps"],
    )


def write_value(cell, value):
    if value is None or value == "":
        return
    cell.set("t", "inlineStr")
    text = XML.SubElement(XML.SubElement(cell, element("is")), element("t"))
    text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    text.text = cell_text(value)


def locations_workbook(rows, niche, city):
    """Fill the styled XLSX template with text cells from one search."""
    data = io.BytesIO()
    with ZipFile(TEMPLATE) as template, ZipFile(data, "w", compression=ZIP_DEFLATED) as output:
        sheet = XML.fromstring(template.read(SHEET))
        grid = sheet.find(element("sheetData"))
        row_elements = list(grid)[1:]
        if len(rows) > len(row_elements):
            raise ValueError("Too many results for XLSX template")
        for unused in row_elements[len(rows):]:
            grid.remove(unused)

        styles = sheet.find(element("pageMargins"))
        insert_at = list(sheet).index(styles)
        sheet.insert(insert_at, XML.Element(element("autoFilter"), {"ref": f"A1:I{len(rows) + 1}"}))
        links = XML.Element(element("hyperlinks"))
        relationships = XML.Element("Relationships", {"xmlns": PACKAGE_REL})

        for row, lead in zip(row_elements, rows):
            values = lead_values(lead, niche, city)
            wrapped_widths = (27, 14, 37, 18, 22, 31, 28)
            lines = max(
                sum(max(1, (len(part) + width - 1) // width) for part in str(value or "").split("\n"))
                for value, width in zip(values, wrapped_widths)
            )
            if lines > 1:
                row.set("ht", str(min(160, lines * 14 + 2)))
            for index, (cell, value) in enumerate(zip(row, values)):
                write_value(cell, value)
                target = None
                if index in (5, 6, 7, 8) and isinstance(value, str) and "\n" not in value:
                    target = external_url(value)
                if target:
                    link_id = f"rId{len(relationships) + 1}"
                    XML.SubElement(links, element("hyperlink"), {"ref": cell.get("r"), f"{{{OFFICE_REL}}}id": link_id})
                    XML.SubElement(relationships, "Relationship", {
                        "Id": link_id, "Type": OFFICE_REL + "/hyperlink", "Target": target, "TargetMode": "External",
                    })

        if len(links):
            sheet.insert(insert_at + 1, links)
            output.writestr("xl/worksheets/_rels/sheet1.xml.rels", XML.tostring(relationships, encoding="utf-8"))
        for member in template.namelist():
            contents = XML.tostring(sheet, encoding="utf-8") if member == SHEET else template.read(member)
            output.writestr(member, contents)
    return data.getvalue()
