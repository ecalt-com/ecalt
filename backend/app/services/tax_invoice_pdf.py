"""PDF for a GST tax invoice or credit note (CGST Rules 46 and 53 particulars)."""
from __future__ import annotations

import io

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from xml.sax.saxutils import escape

from app.services import gst


def _p(text: str, style) -> Paragraph:
    return Paragraph(escape(text or "").replace("\n", "<br/>"), style)


def render(doc: dict) -> bytes:
    styles = getSampleStyleSheet()
    body = styles["BodyText"]
    small = styles["BodyText"].clone("small", fontSize=8, leading=10)
    sup = doc["supplier"] or {}
    cur = doc["currency"]
    is_credit = doc["doc_type"] == "credit_note"
    export = doc["supply_type"].startswith("export")
    issued = doc["issued_at"].astimezone(gst.IST).strftime("%d %b %Y")
    money = lambda m: gst.format_money(m, cur)  # noqa: E731

    if is_credit:
        title = "CREDIT NOTE"
    elif export:
        title = "TAX INVOICE (EXPORT OF SERVICES)"
    else:
        title = "TAX INVOICE"

    buf = io.BytesIO()
    pdf = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=16 * mm, bottomMargin=16 * mm,
                            title=f"{title} {doc['number']}")
    story = [_p(title, styles["Title"]), Spacer(1, 4 * mm)]

    supplier_block = "\n".join(filter(None, [
        sup.get("legal_name"),
        f"Trade name: {sup['trade_name']}" if sup.get("trade_name") and sup.get("trade_name") != sup.get("legal_name") else "",
        sup.get("address"),
        f"GSTIN: {sup.get('gstin', '')}",
        f"State: {gst.STATE_NAMES.get(sup.get('state_code', ''), '')} ({sup.get('state_code', '')})",
    ]))
    meta = [f"{'Credit note' if is_credit else 'Invoice'} no: {doc['number']}", f"Date: {issued}"]
    if is_credit and doc.get("original_number"):
        orig_date = doc["original_issued_at"].astimezone(gst.IST).strftime("%d %b %Y") if doc.get("original_issued_at") else ""
        meta.append(f"Against invoice: {doc['original_number']} dated {orig_date}")
    meta.append(f"Place of supply: {gst.place_label(doc['supply_type'], doc['place_of_supply'])}")
    meta.append(f"Reverse charge: No")

    head = Table([[_p(supplier_block, body), _p("\n".join(meta), body)]], colWidths=[95 * mm, 79 * mm])
    head.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story += [head, Spacer(1, 5 * mm)]

    buyer = "\n".join(filter(None, [
        "Billed to:",
        doc.get("buyer_name") or "Customer",
        doc.get("buyer_email") or "",
        f"Country: {doc['buyer_country']}" if doc.get("buyer_country") else "",
        f"Customer ref: {doc.get('uid') or ''}",
    ]))
    story += [_p(buyer, body), Spacer(1, 5 * mm)]

    label_s = gst.sgst_label(sup.get("state_code", ""))
    rate = doc["tax_rate_bp"] / 100
    rows = [["Description", "SAC", "Qty", "Taxable value"]]
    rows.append([_p(doc["description"], body), doc["sac"], "1", money(doc["taxable_minor"])])
    if doc["cgst_minor"] or doc["sgst_minor"]:
        rows.append(["", "", f"CGST {rate / 2:g}%", money(doc["cgst_minor"])])
        rows.append(["", "", f"{label_s} {rate / 2:g}%", money(doc["sgst_minor"])])
    if doc["igst_minor"] or doc["supply_type"] in ("inter_state", "export_igst"):
        rows.append(["", "", f"IGST {rate:g}%", money(doc["igst_minor"])])
    if doc["supply_type"] == "export_lut":
        rows.append(["", "", "IGST 0%", money(0)])
    rows.append(["", "", "Total" + (" credited" if is_credit else ""), money(doc["gross_minor"])])

    table = Table(rows, colWidths=[92 * mm, 20 * mm, 30 * mm, 32 * mm])
    table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, 0), 0.5, colors.grey),
        ("BOX", (0, 0), (-1, -1), 0.5, colors.grey),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eeeeee")),
        ("ALIGN", (3, 0), (3, -1), "RIGHT"),
        ("FONTNAME", (2, -1), (3, -1), "Helvetica-Bold"),
        ("LINEABOVE", (2, -1), (3, -1), 0.5, colors.grey),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    story += [table, Spacer(1, 4 * mm)]

    notes = [] if doc["supply_type"] == "export_lut" else ["Prices are inclusive of GST."]
    if doc["supply_type"] == "export_lut":
        notes.append("Supply meant for export under LUT without payment of integrated tax"
                     + (f" (LUT ARN {sup['lut_arn']})." if sup.get("lut_arn") else "."))
    elif doc["supply_type"] == "export_igst":
        notes.append("Supply meant for export on payment of integrated tax.")
    if cur != "INR" and doc.get("inr_gross_paise"):
        notes.append(f"Value in INR: {gst.format_money(doc['inr_gross_paise'], 'INR')}"
                     + (f" at {float(doc['fx_rate_inr']):.4f} INR/{cur}." if doc.get("fx_rate_inr") else "."))
    notes.append(f"Payment reference: {doc['provider_payment_id']}")
    notes.append("This is a computer-generated document. For " + (sup.get("legal_name") or "the supplier")
                 + ": Authorised signatory.")
    for n in notes:
        story.append(_p(n, small))

    pdf.build(story)
    return buf.getvalue()
