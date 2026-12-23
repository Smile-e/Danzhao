"""极简 .xlsx 生成器：仅用 Python 标准库，输出可被 Excel / WPS / Numbers 打开的表格。"""
from __future__ import annotations

import io
import re
import zipfile
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence
from xml.sax.saxutils import escape


_ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_VALID_HYPERLINK = re.compile(r"^https?://", re.IGNORECASE)


class TextCell:
    """强制按 Excel 文本格式（numFmtId=49 '@' + inlineStr）写入，避免长数字变科学计数法或丢前导零。"""

    def __init__(self, value: Any) -> None:
        self.value = "" if value is None else str(value)


class HyperlinkCell:
    """写入可直接点击的外部超链接单元格（仅允许 http/https URL）。"""

    def __init__(self, url: str, text: Optional[str] = None) -> None:
        self.url = (url or "").strip()
        self.text = self.url if text is None else str(text)
        self.is_valid = bool(_VALID_HYPERLINK.match(self.url))


def _column_letter(index: int) -> str:
    result = ""
    while index > 0:
        index, remainder = divmod(index - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _xml_text(value: Any) -> str:
    text = _ILLEGAL_XML.sub("", str(value if value is not None else ""))
    return escape(text)


def _sheet_name(name: str) -> str:
    cleaned = re.sub(r"[\[\]:*?/\\]", "_", name).strip("'") or "Sheet"
    return cleaned[:31]


class XlsxBuilder:
    def __init__(self) -> None:
        self.sheets: List[Dict[str, Any]] = []

    def add_sheet(
        self,
        name: str,
        rows: Sequence[Sequence[Any]],
        widths: Optional[Sequence[float]] = None,
        autofilter: bool = False,
        freeze_header: bool = True,
    ) -> None:
        self.sheets.append({
            "name": _sheet_name(name),
            "rows": [list(row) for row in rows],
            "widths": list(widths or []),
            "autofilter": autofilter,
            "freeze_header": freeze_header,
        })

    def _sheet_xml(self, sheet: Dict[str, Any]) -> tuple[str, List[tuple[str, str, str]]]:
        rows: List[List[Any]] = sheet["rows"]
        max_cols = max((len(row) for row in rows), default=1)
        max_rows = max(len(rows), 1)
        last_col = _column_letter(max_cols)
        dimension = f"A1:{last_col}{max_rows}"
        hyperlinks: List[tuple[str, str, str]] = []

        parts = [
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">',
            f'<dimension ref="{dimension}"/>',
            '<sheetViews><sheetView workbookViewId="0">',
        ]
        if sheet["freeze_header"]:
            parts.append('<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>')
        parts.append('</sheetView></sheetViews>')
        parts.append('<sheetFormatPr defaultRowHeight="20"/>')

        widths = sheet["widths"]
        if widths:
            parts.append("<cols>")
            for index, width in enumerate(widths[:max_cols], start=1):
                parts.append(
                    f'<col min="{index}" max="{index}" width="{float(width):.1f}" customWidth="1"/>'
                )
            parts.append("</cols>")

        parts.append("<sheetData>")
        for row_index, row in enumerate(rows, start=1):
            height = ' ht="26" customHeight="1"' if row_index == 1 else ""
            parts.append(f'<row r="{row_index}"{height}>')
            for col_index, value in enumerate(row, start=1):
                ref = f"{_column_letter(col_index)}{row_index}"
                if row_index == 1:
                    raw = value.value if isinstance(value, TextCell) else (value.text if isinstance(value, HyperlinkCell) else value)
                    text = _xml_text("" if raw is None else raw)
                    parts.append(
                        f'<c r="{ref}" s="1" t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'
                    )
                    continue
                if isinstance(value, HyperlinkCell):
                    text = _xml_text(value.text)
                    if value.is_valid:
                        rel_id = f"rId{len(hyperlinks) + 1}"
                        hyperlinks.append((ref, rel_id, value.url))
                        parts.append(
                            f'<c r="{ref}" s="5" t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'
                        )
                    else:
                        parts.append(
                            f'<c r="{ref}" s="2" t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'
                        )
                    continue
                if isinstance(value, TextCell):
                    text = _xml_text(value.value)
                    parts.append(
                        f'<c r="{ref}" s="4" t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'
                    )
                    continue
                if isinstance(value, bool):
                    value = "是" if value else "否"
                    style = 2
                elif isinstance(value, (int, float)):
                    style = 3
                else:
                    style = 2
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    parts.append(f'<c r="{ref}" s="{style}"><v>{value}</v></c>')
                else:
                    text = _xml_text("" if value is None else value)
                    parts.append(
                        f'<c r="{ref}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'
                    )
            parts.append("</row>")
        parts.append("</sheetData>")
        if sheet["autofilter"] and max_rows >= 1:
            parts.append(f'<autoFilter ref="A1:{last_col}{max_rows}"/>')
        if hyperlinks:
            parts.append("<hyperlinks>")
            for ref, rel_id, _url in hyperlinks:
                parts.append(f'<hyperlink ref="{ref}" r:id="{rel_id}"/>')
            parts.append("</hyperlinks>")
        parts.append("</worksheet>")
        return "".join(parts), hyperlinks

    def to_bytes(self) -> bytes:
        if not self.sheets:
            self.add_sheet("Sheet1", [[""]])
        buffer = io.BytesIO()
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(
                "[Content_Types].xml",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
                + "".join(
                    f'<Override PartName="/xl/worksheets/sheet{index}.xml" '
                    'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                    for index in range(1, len(self.sheets) + 1)
                )
                + '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
                '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>'
                "</Types>",
            )
            archive.writestr(
                "_rels/.rels",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
                '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>'
                "</Relationships>",
            )
            archive.writestr(
                "docProps/core.xml",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
                'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
                "<dc:title>单招线索雷达导出</dc:title><dc:creator>单招线索雷达</dc:creator>"
                f'<dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created>'
                f'<dcterms:modified xsi:type="dcterms:W3CDTF">{now}</dcterms:modified>'
                "</cp:coreProperties>",
            )
            archive.writestr(
                "docProps/app.xml",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties" '
                'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
                "<Application>单招线索雷达</Application></Properties>",
            )

            sheet_count = len(self.sheets)
            sheet_rels = "".join(
                f'<Relationship Id="rId{index}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
                f'Target="worksheets/sheet{index}.xml"/>'
                for index in range(1, sheet_count + 1)
            )
            sheet_rels += (
                f'<Relationship Id="rId{sheet_count + 1}" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            )
            archive.writestr(
                "xl/_rels/workbook.xml.rels",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                + sheet_rels
                + "</Relationships>",
            )
            archive.writestr(
                "xl/workbook.xml",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                "<sheets>"
                + "".join(
                    f'<sheet name="{_xml_text(sheet["name"])}" sheetId="{index}" r:id="rId{index}"/>'
                    for index, sheet in enumerate(self.sheets, start=1)
                )
                + "</sheets></workbook>",
            )
            archive.writestr("xl/styles.xml", _STYLES_XML)
            for index, sheet in enumerate(self.sheets, start=1):
                sheet_xml, hyperlinks = self._sheet_xml(sheet)
                archive.writestr(f"xl/worksheets/sheet{index}.xml", sheet_xml)
                if hyperlinks:
                    rels_xml = (
                        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                        + "".join(
                            f'<Relationship Id="{rel_id}" '
                            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
                            f'''Target="{escape(url, {'"': '&quot;'})}" TargetMode="External"/>'''
                            for _ref, rel_id, url in hyperlinks
                        )
                        + "</Relationships>"
                    )
                    archive.writestr(f"xl/worksheets/_rels/sheet{index}.xml.rels", rels_xml)
        return buffer.getvalue()


_STYLES_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    '<fonts count="3">'
    '<font><sz val="11"/><color rgb="FF243B34"/><name val="Calibri"/><family val="2"/></font>'
    '<font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/><family val="2"/></font>'
    '<font><u/><sz val="11"/><color rgb="FF1D4ED8"/><name val="Calibri"/><family val="2"/></font>'
    "</fonts>"
    '<fills count="3">'
    '<fill><patternFill patternType="none"/></fill>'
    '<fill><patternFill patternType="gray125"/></fill>'
    '<fill><patternFill patternType="solid"><fgColor rgb="FF1F6E58"/><bgColor indexed="64"/></patternFill></fill>'
    "</fills>"
    '<borders count="2">'
    "<border><left/><right/><top/><bottom/><diagonal/></border>"
    '<border><left style="thin"><color rgb="FFD9E2DC"/></left><right style="thin"><color rgb="FFD9E2DC"/></right>'
    '<top style="thin"><color rgb="FFD9E2DC"/></top><bottom style="thin"><color rgb="FFD9E2DC"/></bottom><diagonal/></border>'
    "</borders>"
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    '<cellXfs count="6">'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
    '<xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
    '<alignment horizontal="center" vertical="center" wrapText="1"/></xf>'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1">'
    '<alignment vertical="top" wrapText="1"/></xf>'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1">'
    '<alignment horizontal="center" vertical="top"/></xf>'
    '<xf numFmtId="49" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyBorder="1" applyAlignment="1">'
    '<alignment vertical="top" wrapText="1"/></xf>'
    '<xf numFmtId="0" fontId="2" fillId="0" borderId="1" xfId="0" applyFont="1" applyBorder="1" applyAlignment="1">'
    '<alignment vertical="top" wrapText="1"/></xf>'
    "</cellXfs>"
    '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
    '<dxfs count="0"/>'
    '<tableStyles count="0" defaultTableStyle="TableStyleMedium2" defaultPivotStyle="PivotStyleLight16"/>'
    "</styleSheet>"
)
