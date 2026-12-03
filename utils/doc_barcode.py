"""Printed-document helpers (2026-12-02, Pankaj): a scannable Code128 barcode
as inline SVG, and the PAN read from a GSTIN. Registered as Jinja filters
(templates_config.py): {{ value | barcode_svg }} and {{ gstin | pan_from_gstin }}.
Used by the shared document header templates/_doc_head.html on the Tax
Invoice, Delivery Challan and Rental / Returnable prints."""
import io
import re


def barcode_svg(value) -> str:
    """Code128 of `value` as an inline <svg> (no XML prolog), sized in px with
    a viewBox so it scales; '' for an empty value or if it can't be drawn."""
    value = (str(value) if value is not None else "").strip()
    if not value:
        return ""
    try:
        import barcode
        from barcode.writer import SVGWriter
        buf = io.BytesIO()
        barcode.get("code128", value, writer=SVGWriter()).write(buf, options={
            "module_width": 0.3, "module_height": 12, "quiet_zone": 3,
            "write_text": False, "font_size": 0, "text_distance": 0})
        svg = buf.getvalue().decode("utf-8")
        svg = svg[svg.index("<svg"):]
        m = re.search(r'width="([\d.]+)mm" height="([\d.]+)mm"', svg)
        if not m:
            return ""
        w, h = m.group(1), m.group(2)
        px = min(200, round(float(w) * 2.7))      # small label: ~0.21 mm bars, capped for long values
        svg = svg.replace(m.group(0), f'width="{px}" height="30" viewBox="0 0 {w} {h}" preserveAspectRatio="none"', 1)
        return re.sub(r'="([\d.]+)mm"', r'="\1"', svg)
    except Exception:
        return ""


_GSTIN = re.compile(r"^\d{2}([0-9A-Z]{10})[0-9A-Z]{3}$")


def pan_from_gstin(gstin) -> str:
    """PAN = characters 3-12 of a 15-character GSTIN (state code + PAN + 3);
    '' when the GSTIN isn't 15 letters / digits."""
    m = _GSTIN.match(re.sub(r"\s", "", (str(gstin) if gstin else "")).upper())
    return m.group(1) if m else ""
