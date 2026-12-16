"""ONVO (pago con tarjeta) — la única fuente de las tarifas y del cálculo.

Verificado 2026-12-15 contra 3 liquidaciones reales de Pauly & Co
(bruto → comisión / retención de IVA / neto):
    $2,070.00  → $49.94  / $16.08    / $2,003.98
    $5,894.90  → $141.72 / $45.80    / $5,707.38
    $21,017.23 → $504.69 / $1,116.02 / $19,396.52  (oct 2025, retención anterior ~5.31%)
- Comisión = 2.4% del bruto + ~$0.25 fijo por pago (ajuste a las liquidaciones; parece un monto en
  colones, varía unos centavos con el tipo de cambio). No hay IVA aparte.
- Retención de IVA = 0.777% del bruto (Hacienda; ONVO avisa que puede cambiar).
  NO es costo: es un adelanto del IVA que se acredita en la declaración mensual.
- $3 por cada liquidación en tiempo real (depósito inmediato).
Tarifa pública de ONVO: 3.9% + $0.35; la de Pauly es negociada.

La usan la pestaña Pagos/ONVO de Proyectos (`webapp/blueprints/projects_payments.py`)
y el cargo por tarjeta de las cotizaciones sencillas (`proposals/simple_quote.py`).
"""
from __future__ import annotations

CARD_PCT = 0.024
FIXED_USD = 0.25
PAYOUT_USD = 3.00
IVA_RETENTION_PCT = 0.00777


def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def breakdown(gross: float, pct: float, fixed_usd: float = 0.0, payout_usd: float = 0.0,
              retention_pct: float = 0.0) -> dict:
    """Un pago: lo que rebaja ONVO y lo que llega al banco.
    Transferencia bancaria = todo en 0 → neto == bruto."""
    gross = _num(gross)
    commission = round(gross * _num(pct) + _num(fixed_usd), 2) if _num(pct) or _num(fixed_usd) else 0.0
    payout = round(_num(payout_usd), 2)
    retention = round(gross * _num(retention_pct), 2)
    cost = round(commission + payout, 2)
    return {
        "gross": round(gross, 2),
        "commission": commission,        # costo
        "payout": payout,                # costo
        "cost": cost,                    # lo que se registra como gasto Banco
        "iva_retention": retention,      # NO es costo: se acredita en la declaración de IVA
        "net_deposited": round(gross - cost - retention, 2),
    }


def payment_breakdown(p: dict) -> dict:
    """`breakdown()` de una fila de `project_payments`."""
    return breakdown(p.get("amount_usd"), p.get("onvo_commission_pct"), p.get("onvo_fixed_usd"),
                     p.get("onvo_payout_usd"), p.get("iva_retention_pct"))


def summary(payments: list[dict]) -> dict:
    """Totales de los pagos YA recibidos (paid), sumando las cifras redondeadas por pago."""
    keys = ("gross", "commission", "payout", "cost", "iva_retention", "net_deposited")
    tot = {k: 0.0 for k in keys}
    for p in payments:
        if not p.get("paid"):
            continue
        b = payment_breakdown(p)
        for k in keys:
            tot[k] += b[k]
    return {k: round(v, 2) for k, v in tot.items()}


def surcharge(base_total: float, payments: int = 1, iva_rate: float = 0.13) -> float:
    """Cargo a sumar a una cotización (más su IVA) para que, después de ONVO,
    llegue completo el monto cotizado. La comisión también se cobra sobre el
    cargo y su IVA, por eso se despeja:
        cargo = (% × base + fijos) / (1 − % × (1 + IVA)).
    La retención de IVA no entra: se recupera en la declaración."""
    payments = max(1, int(payments or 1))
    fixed = (FIXED_USD + PAYOUT_USD) * payments
    return round((CARD_PCT * base_total + fixed) / (1 - CARD_PCT * (1 + iva_rate)), 2)
