from __future__ import annotations
"""Pagos / ONVO tab — Phase 22 Step 8, rehecho 2026-12-15 con el modelo REAL de
ONVO (`calculations/onvo.py`, verificado contra liquidaciones reales).

Por pago, `project_payments` guarda: `onvo_commission_pct` (2.4%),
`onvo_fixed_usd` (fijo por pago, ~$0.25), `onvo_payout_usd` ($3 por liquidación
en tiempo real) e `iva_retention_pct` (0.777%, retención de Hacienda). El modelo
anterior (2.4% + 13% de IVA sobre la comisión, columna `onvo_iva_pct`) no
coincidía con los estados de cuenta; esa columna queda en 0.

- Comisión + liquidación = COSTO (lo que "Registrar como gasto Banco" anota).
- Retención de IVA = NO es costo: se rebaja del depósito, pero Hacienda la
  acredita en la declaración de IVA. Se muestra aparte, como recuperable.
- Neto depositado = bruto − comisión − liquidación − retención.

**⚠ No hay columna `method`**: el botón Transferencia / ONVO tarjeta de
`_pagos.html` solo llena los cuatro campos (todo 0, o las tarifas de
`calculations/onvo.py`); todos siguen editables a mano.

**⚠ Cada cifra mostrada se calcula de nuevo** (`onvo.payment_breakdown()`) a
partir de las tarifas guardadas; `net_deposited` se escribe al guardar, pero
nunca se lee para mostrar.

Dos rutas de escritura, registradas en `webapp.blueprints.projects.bp`:
- `POST /<pid>/pago/<payment_id>/onvo` — el Guardar de cada pago en esta
  pestaña. Es la ÚNICA ruta que escribe los campos de ONVO y `net_deposited`
  (`projects_budget.py:pago_guardar` nunca los toca; no deben fusionarse).
- `POST /<pid>/pago/<payment_id>/banco-expense` — "Registrar comisión como
  gasto Banco": una sola fila `project_expenses` (`category='banco'`, monto =
  comisión + liquidación, `iva_rate=0`, `notes` con la marca
  `onvo:{payment_id}`); si ya existe, se rechaza con un mensaje visible.

Ambas vuelven a dibujar el panel desde un `detail_ctx()` fresco. Esta pestaña
nunca alimenta utilidad/IVA a pagar: el resumen sale de `onvo.summary()` sobre
pagos recibidos, y la línea Recibido/Pendiente es la de `detail_ctx()` tal cual.
"""
from flask import render_template, request

from webapp.blueprints.projects_common import detail_ctx, fmt_usd


def _parse_pct(raw) -> float:
    """`"2.4"` (por ciento) -> `0.024`. Vacío, inválido o negativo -> 0."""
    try:
        pct = float(raw)
    except (TypeError, ValueError):
        return 0.0
    return pct / 100 if pct > 0 else 0.0


def _parse_usd(raw) -> float:
    try:
        v = float(str(raw).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        return 0.0
    return round(v, 2) if v > 0 else 0.0


def _pct_input(rate) -> str:
    """`0.024` -> `"2.4"` para un `<input type="number">`."""
    pct = round(float(rate or 0) * 100, 4)
    text = f"{pct:.4f}".rstrip("0").rstrip(".")
    return text or "0"


def _usd_input(v) -> str:
    v = round(float(v or 0), 2)
    return f"{v:.2f}".rstrip("0").rstrip(".") or "0"


def _has_banco_expense(expenses: list[dict], payment_id) -> bool:
    """¿Ya se registró la comisión de este pago como gasto Banco? Por la marca
    `onvo:{payment_id}`, nunca por el monto."""
    marker = f"onvo:{payment_id}"
    return any(
        e.get("category") == "banco" and marker in (e.get("notes") or "")
        for e in expenses
    )


def render_panel(ctx: dict, *, error: str | None = None, banco_message: str | None = None) -> str:
    """Dibuja `projects/_pagos.html` a partir de un `detail_ctx()`."""
    from calculations import onvo

    project = ctx["project"]
    payments = ctx["bundle"]["payments"]
    expenses = ctx["bundle"]["expenses"]

    payment_rows = []
    for p in payments:
        b = onvo.payment_breakdown(p)
        is_transfer = not (float(p.get("onvo_commission_pct") or 0) or float(p.get("onvo_fixed_usd") or 0)
                           or float(p.get("onvo_payout_usd") or 0) or float(p.get("iva_retention_pct") or 0))
        payment_rows.append({
            "id": p.get("id"),
            "payment_number": p.get("payment_number"),
            "amount_str": fmt_usd(b["gross"]),
            "is_transferencia": is_transfer,
            "commission_pct_input": _pct_input(p.get("onvo_commission_pct")),
            "fixed_input": _usd_input(p.get("onvo_fixed_usd")),
            "payout_input": _usd_input(p.get("onvo_payout_usd")),
            "retention_pct_input": _pct_input(p.get("iva_retention_pct")),
            "commission_str": fmt_usd(b["commission"]),
            "payout_str": fmt_usd(b["payout"]),
            "retention_str": fmt_usd(b["iva_retention"]),
            "net_str": fmt_usd(b["net_deposited"]),
            "paid": bool(p.get("paid")),
            "paid_date": p.get("paid_date") or "",
            "bank_account": p.get("bank_account") or "",
            "notes": p.get("notes") or "",
            "banco_registered": _has_banco_expense(expenses, p.get("id")),
            "banco_fee_total": b["cost"],
        })

    s = onvo.summary(payments)

    return render_template(
        "projects/_pagos.html",
        pid=project["id"],
        client_name=ctx["client_name"],
        contract_str=ctx["contract_str"],
        payment_rows=payment_rows,
        default_commission_pct=_pct_input(onvo.CARD_PCT),
        default_fixed=_usd_input(onvo.FIXED_USD),
        default_payout=_usd_input(onvo.PAYOUT_USD),
        default_retention_pct=_pct_input(onvo.IVA_RETENTION_PCT),
        summary_gross_str=fmt_usd(s["gross"]),
        summary_cost_str=fmt_usd(s["cost"]),
        summary_retention_str=fmt_usd(s["iva_retention"]),
        summary_net_str=fmt_usd(s["net_deposited"]),
        recibido_line=ctx["recibido_line"],
        error=error,
        banco_message=banco_message,
    )


def _fresh_panel_or_error(pid: str, *, error=None, banco_message=None):
    try:
        ctx = detail_ctx(pid, active_tab="pagos")
    except Exception as exc:
        return render_template("admin/_error.html", message=f"Error cargando proyecto: {exc}")
    if ctx is None:
        return render_template("admin/_error.html", message="Proyecto no encontrado.")
    return render_panel(ctx, error=error, banco_message=banco_message)


def register(bp):
    @bp.route("/<pid>/pago/<payment_id>/onvo", methods=["POST"])
    def pago_onvo_guardar(pid, payment_id):
        from calculations import onvo
        from database.projects_db import update_payment

        form = request.form
        rates = {
            "onvo_commission_pct": _parse_pct(form.get("commission_pct")),
            "onvo_fixed_usd": _parse_usd(form.get("fixed_usd")),
            "onvo_payout_usd": _parse_usd(form.get("payout_usd")),
            "iva_retention_pct": _parse_pct(form.get("retention_pct")),
        }
        paid = form.get("paid") == "on"
        paid_date = (form.get("paid_date") or "").strip() or None
        bank_account = (form.get("bank_account") or "").strip() or None
        notes = (form.get("notes") or "").strip() or None

        error = None
        try:
            ctx = detail_ctx(pid, active_tab="pagos")
        except Exception as exc:
            return render_template("admin/_error.html", message=f"Error cargando proyecto: {exc}")
        if ctx is None:
            return render_template("admin/_error.html", message="Proyecto no encontrado.")

        payment = next((p for p in ctx["bundle"]["payments"] if str(p.get("id")) == str(payment_id)), None)
        if payment is None:
            error = "Pago no encontrado."
        else:
            # El monto bruto sale siempre de la fila guardada, nunca del formulario.
            b = onvo.payment_breakdown({**payment, **rates})
            try:
                update_payment(
                    payment_id, **rates, onvo_iva_pct=0, net_deposited=b["net_deposited"],
                    paid=paid, paid_date=paid_date, bank_account=bank_account, notes=notes,
                )
            except Exception as exc:
                error = f"Error al guardar el pago: {exc}"

        return _fresh_panel_or_error(pid, error=error)

    @bp.route("/<pid>/pago/<payment_id>/banco-expense", methods=["POST"])
    def pago_banco_expense(pid, payment_id):
        from calculations import onvo
        from database.projects_db import add_expense

        try:
            ctx = detail_ctx(pid, active_tab="pagos")
        except Exception as exc:
            return render_template("admin/_error.html", message=f"Error cargando proyecto: {exc}")
        if ctx is None:
            return render_template("admin/_error.html", message="Proyecto no encontrado.")

        payment = next((p for p in ctx["bundle"]["payments"] if str(p.get("id")) == str(payment_id)), None)
        banco_message = None
        if payment is None:
            banco_message = "Pago no encontrado."
        elif _has_banco_expense(ctx["bundle"]["expenses"], payment_id):
            banco_message = "Ya existe un gasto de Banco registrado para este pago."
        else:
            b = onvo.payment_breakdown(payment)
            if b["cost"] <= 0:
                banco_message = "Este pago no tiene comisión ONVO que registrar."
            else:
                desc = f"Comisión ONVO — Pago {payment.get('payment_number')}"
                if b["payout"]:
                    desc += " (incluye liquidación)"
                try:
                    add_expense(pid, "banco", desc, b["cost"], iva_rate=0, notes=f"onvo:{payment_id}")
                except Exception as exc:
                    banco_message = f"Error al registrar el gasto: {exc}"

        return _fresh_panel_or_error(pid, banco_message=banco_message)
