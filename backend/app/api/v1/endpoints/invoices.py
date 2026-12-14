"""GST tax invoices: the account holder's own documents, and admin reports.

  GET  /invoices                         account holder's invoices and credit notes
  GET  /invoices/{id}/pdf                one of them as PDF
  GET  /admin/tax/documents?month=       admin: documents supplied in a month
  GET  /admin/tax/documents/{id}/pdf     admin: any document as PDF
  GET  /admin/tax/reports/{kind}?month=  admin: CSV (register | b2cs | exports)
  POST /admin/tax/backfill?days=         admin: issue anything missed
"""
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

from app.core.auth import get_account_holder, get_admin_user
from app.services import tax_invoice_service as tax

router = APIRouter()
admin_router = APIRouter()


def _pdf_response(doc: dict) -> Response:
    # Imported here so a missing PDF library can only break PDF downloads,
    # never app start-up.
    from app.services import tax_invoice_pdf
    pdf = tax_invoice_pdf.render(doc)
    filename = doc["number"].replace("/", "-") + ".pdf"
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"',
                 "Cache-Control": "private, no-store"},
    )


def _month_range(month: str) -> tuple[date, date]:
    try:
        year, mon = (int(x) for x in month.split("-"))
        start = date(year, mon, 1)
    except ValueError:
        raise HTTPException(status_code=400, detail={"error": "invalid_month", "message": "Use YYYY-MM"})
    end = date(year + (mon == 12), 1 if mon == 12 else mon + 1, 1)
    return start, end


def _serialize(doc: dict) -> dict:
    out = {k: v for k, v in doc.items() if k not in ("supplier", "evidence")}
    for k in ("id", "original_document_id"):
        if out.get(k) is not None:
            out[k] = str(out[k])
    if out.get("fx_rate_inr") is not None:
        out["fx_rate_inr"] = float(out["fx_rate_inr"])
    return out


@router.get("")
def list_my_invoices(uid: str = Depends(get_account_holder)):
    if not tax.is_enabled():
        return {"enabled": False, "documents": []}
    return {"enabled": True, "documents": [_serialize(d) for d in tax.list_for_user(uid)]}


@router.get("/{doc_id}/pdf")
def my_invoice_pdf(doc_id: str, uid: str = Depends(get_account_holder)):
    doc = tax.get_document(doc_id) if tax.is_enabled() else None
    if not doc or doc["uid"] != uid:
        raise HTTPException(status_code=404, detail="Invoice not found")
    return _pdf_response(doc)


@admin_router.get("/documents")
def admin_documents(month: str = Query(..., pattern=r"^\d{4}-\d{2}$"), _: str = Depends(get_admin_user)):
    start, end = _month_range(month)
    return {"enabled": tax.is_enabled(), "documents": [_serialize(d) for d in tax.documents_between(start, end)]}


@admin_router.get("/documents/{doc_id}/pdf")
def admin_document_pdf(doc_id: str, _: str = Depends(get_admin_user)):
    doc = tax.get_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    return _pdf_response(doc)


@admin_router.get("/reports/{kind}")
def admin_report(kind: str, month: str = Query(..., pattern=r"^\d{4}-\d{2}$"),
                 _: str = Depends(get_admin_user)):
    if kind not in ("register", "b2cs", "exports"):
        raise HTTPException(status_code=404, detail="Unknown report")
    start, end = _month_range(month)
    body = tax.report_csv(kind, tax.documents_between(start, end))
    return Response(
        content=body,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="gst-{kind}-{month}.csv"'},
    )


@admin_router.post("/backfill")
async def admin_backfill(days: int = Query(3, ge=1, le=31), _: str = Depends(get_admin_user)):
    if not tax.is_enabled():
        raise HTTPException(status_code=409, detail={"error": "gst_disabled",
                                                     "message": "GST invoicing is off or misconfigured"})
    return await run_in_threadpool(tax.backfill, days)
