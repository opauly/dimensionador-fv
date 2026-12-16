"""Cotización sencilla (2026-12-15): trabajos de servicio — mantenimiento,
reparación, instalación eléctrica u otro — cotizados con la misma numeración,
versiones y PDF que el wizard, pero solo con líneas libres (mano de obra,
materiales, transporte…) y un cargo OPCIONAL por pago con tarjeta (ONVO).

Blob guardado en `proposal_versions.data` (meta.kind = "simple"):
    meta:    {kind, language}
    client:  {name, location}
    intro:   texto del párrafo inicial
    notes:   [líneas de "Notas adicionales"]
    card:    {enabled, payments}
    project_id: proyecto al que se vincula al crearla (opcional)
    costs:   {line_items, subtotal_usd, iva_usd, total_usd, card_fee}
`costs.line_items` usa la misma forma que el wizard ({item, item_en, qty,
unit_cost, total, iva_pct, specs, specs_en}), así que pasar la cotización a un
proyecto (contrato, IVA, presupuesto) funciona sin cambios. El cargo de tarjeta
es una línea más, marcada con `card_fee: True`, recalculada cada vez.
"""
from __future__ import annotations

from datetime import date

KIND = "simple"

TYPE_LABELS = {
    "mantenimiento": ("Mantenimiento", "Maintenance"),
    "reparacion": ("Reparación", "Repair"),
    "electrico": ("Instalación eléctrica", "Electrical installation"),
    "otro": ("Servicios", "Services"),
}

# ── ONVO (tarjeta) ── tarifas y cálculo en calculations/onvo.py (misma fuente que
# la pestaña Pagos/ONVO de Proyectos).
from calculations import onvo as _onvo

ONVO_PCT = _onvo.CARD_PCT
ONVO_FIXED_USD = _onvo.FIXED_USD
ONVO_PAYOUT_USD = _onvo.PAYOUT_USD
CARD_FEE_IVA = 0.13

CARD_ITEM = ("Cargo por pago con tarjeta", "Credit card payment fee")


def _r2(v: float) -> float:
    return round(float(v) + 0.0, 2)


def _num(v, default: float | None = 0.0) -> float | None:
    try:
        s = str(v).replace(",", "").replace("$", "").strip()
        return float(s) if s != "" else default
    except (TypeError, ValueError):
        return default


def card_fee(base_total: float, payments: int = 1) -> dict:
    """Cargo que, sumado a la cotización (con su IVA), cubre exactamente lo que
    ONVO rebaja: 2.4% del monto cobrado + (fijo + $3 de liquidación) por pago.
    El cargo lleva IVA y la comisión también se cobra sobre ese IVA, por eso se
    despeja: cargo = (2.4% × base + fijos) / (1 − 2.4% × 1.13)."""
    payments = max(1, int(payments or 1))
    fixed = (ONVO_FIXED_USD + ONVO_PAYOUT_USD) * payments
    fee = _onvo.surcharge(base_total, payments, CARD_FEE_IVA)
    return {
        "amount_usd": fee,
        "payments": payments,
        "fixed_usd": _r2(fixed),
        "pct_of_base": round(fee / base_total * 100, 2) if base_total else 0.0,
    }


def card_specs(fee: dict) -> tuple[str, str]:
    n = fee["payments"]
    pagos_es = "1 pago" if n == 1 else f"{n} pagos"
    pagos_en = "1 payment" if n == 1 else f"{n} payments"
    per = ONVO_FIXED_USD + ONVO_PAYOUT_USD
    amt = fee["amount_usd"]
    iva = _r2(amt * CARD_FEE_IVA)
    pct = round(CARD_FEE_IVA * 100)
    es = (f"Comisión ONVO {ONVO_PCT * 100:.1f}% + ${per:,.2f} por pago ({pagos_es}): ${amt:,.2f}, "
          f"más IVA {pct}% sobre este cargo: ${iva:,.2f}")
    en = (f"ONVO fee {ONVO_PCT * 100:.1f}% + ${per:,.2f} per payment ({pagos_en}): ${amt:,.2f}, "
          f"plus {pct}% VAT on this fee: ${iva:,.2f}")
    return es, en


def default_notes(language: str = "es", card: bool = False) -> list[str]:
    """Notas por defecto. Con pago con tarjeta: un solo pago por ONVO (el cargo
    de tarjeta ya va en la tabla de costos)."""
    if card:
        if language == "en":
            return [
                "Payment by credit card through ONVO; the card fee is shown as a separate line",
                "Estimated duration: to be coordinated with the client",
                "An electronic invoice is provided for the full amount",
                "Bank transfer is also accepted, in which case the card fee does not apply:",
            ]
        return [
            "Pago con tarjeta de crédito por medio de ONVO; el cargo por tarjeta se detalla en una línea aparte",
            "Duración estimada: a coordinar con el cliente",
            "Se entrega factura electrónica por el monto total",
            "También se acepta transferencia bancaria, en cuyo caso no aplica el cargo por tarjeta:",
        ]
    if language == "en":
        return [
            "We request an initial payment of 50% in advance and the remaining 50% upon completion of the work",
            "Estimated duration: to be coordinated with the client",
            "An electronic invoice is provided for the full amount",
            "Payments are made via bank transfer to the following account:",
        ]
    return [
        "Solicitamos un pago inicial del 50% por adelantado y el 50% restante contra entrega del trabajo",
        "Duración estimada: a coordinar con el cliente",
        "Se entrega factura electrónica por el monto total",
        "Los pagos se realizan mediante transferencia bancaria a la siguiente cuenta:",
    ]


def default_intro(system_type: str, language: str = "es") -> str:
    if language == "en":
        return ("This quotation details the labor and materials required for the work described below. "
                "Prices are in US dollars.")
    return ("Esta cotización detalla la mano de obra y los materiales necesarios para los trabajos "
            "descritos a continuación. Precios en dólares estadounidenses.")


def new_blob(client_name: str, location: str = "", system_type: str = "mantenimiento",
             language: str = "es", project_id: str | None = None, services: list[dict] | None = None) -> dict:
    lines = [service_line(s) for s in (services or [])]
    blob = {
        "meta": {"kind": KIND, "language": language},
        "client": {"name": client_name, "location": location},
        "intro": default_intro(system_type, language),
        "notes": default_notes(language),
        "card": {"enabled": False, "payments": 1},
        "project_id": project_id,
        "costs": {"line_items": lines},
    }
    return compute(blob)


def service_line(s: dict) -> dict:
    """A service_defaults row (Administración → Servicios) → a quote line."""
    return {
        "item": s.get("item") or "",
        "item_en": s.get("item_en") or s.get("item") or "",
        "qty": 1.0,
        "unit_cost": float(s.get("unit_cost_usd") or 0),
        "iva_pct": float(s.get("iva_pct") if s.get("iva_pct") is not None else 0.13),
        "specs": s.get("specs") or "",
        "specs_en": s.get("specs_en") or s.get("specs") or "",
    }


def has_content(li: dict) -> bool:
    return bool((li.get("item") or "").strip() or float(li.get("total") or 0))


def is_simple(blob: dict | None) -> bool:
    return ((blob or {}).get("meta") or {}).get("kind") == KIND


def compute(blob: dict) -> dict:
    """Recalcula totales y el cargo de tarjeta. Devuelve el blob actualizado."""
    costs = dict(blob.get("costs") or {})
    lines = [li for li in (costs.get("line_items") or []) if not li.get("card_fee")]
    subtotal = iva = 0.0
    out = []
    for li in lines:
        qty = li.get("qty")
        unit = float(li.get("unit_cost") or 0)
        total = _r2((1.0 if qty is None else float(qty)) * unit)
        rate = float(li.get("iva_pct") or 0)
        subtotal += total
        iva += _r2(total * rate)
        out.append({**li, "total": total, "iva_pct": rate})
    base_total = _r2(subtotal + iva)

    card = blob.get("card") or {}
    fee_info = None
    if card.get("enabled") and base_total > 0:
        fee_info = card_fee(base_total, card.get("payments") or 1)
        specs_es, specs_en = card_specs(fee_info)
        fee_line = {
            "item": CARD_ITEM[0], "item_en": CARD_ITEM[1], "qty": None,
            "unit_cost": fee_info["amount_usd"], "total": fee_info["amount_usd"],
            "iva_pct": CARD_FEE_IVA, "specs": specs_es, "specs_en": specs_en,
            "card_fee": True,
        }
        out.append(fee_line)
        subtotal += fee_info["amount_usd"]
        iva += _r2(fee_info["amount_usd"] * CARD_FEE_IVA)

    subtotal, iva = _r2(subtotal), _r2(iva)
    costs.update({
        "line_items": out,
        "subtotal_usd": subtotal,
        "iva_usd": iva,
        "total_usd": _r2(subtotal + iva),
        "base_total_usd": base_total,
        "card_fee": fee_info,
    })
    return {**blob, "costs": costs}


def apply_form(blob: dict, form) -> dict:
    """Lee el formulario del editor (líneas, cliente, notas, tarjeta) al blob."""
    blob = dict(blob)
    lang = form.get("language") or (blob.get("meta") or {}).get("language") or "es"
    blob["meta"] = {**(blob.get("meta") or {}), "kind": KIND, "language": "en" if lang == "en" else "es"}
    blob["client"] = {
        **(blob.get("client") or {}),
        "name": (form.get("client_name") or "").strip(),
        "location": (form.get("location") or "").strip(),
    }
    blob["intro"] = (form.get("intro") or "").strip()
    blob["notes"] = [ln.strip() for ln in (form.get("notes") or "").splitlines() if ln.strip()]
    try:
        payments = max(1, min(12, int(form.get("card_payments") or 1)))
    except ValueError:
        payments = 1
    # A hidden "0" precedes the checkbox so an unchecked box still posts the field.
    blob["card"] = {"enabled": "1" in form.getlist("card_enabled"), "payments": payments}

    items = form.getlist("item")
    lines = []
    for i, name in enumerate(items):
        def g(key, default=""):
            vals = form.getlist(key)
            return vals[i] if i < len(vals) else default
        # Every row is kept, even a blank one just added: the editor's row
        # indices (Quitar) must match the blob. Blank rows never reach the PDF.
        name = (name or "").strip()
        name_en = (g("item_en") or "").strip()
        specs = (g("specs") or "").strip()
        specs_en = (g("specs_en") or "").strip()
        lines.append({
            "item": name or name_en,
            "item_en": name_en or name,
            "qty": _num(g("qty"), None),
            "unit_cost": _num(g("unit_cost"), 0.0) or 0.0,
            "iva_pct": 0.13 if g("iva", "13") == "13" else 0.0,
            "specs": specs or specs_en,
            "specs_en": specs_en or specs,
        })
    blob["costs"] = {**(blob.get("costs") or {}), "line_items": lines}
    return compute(blob)


# ── PDF ──────────────────────────────────────────────────────────────────────

def _usd(v: float) -> str:
    return f"${v:,.2f}"


_EN_CACHE: dict[str, str] = {}

_EN_PROMPT = """Translate each of these texts from a solar/electrical service quotation into English (US).

Rules:
- Keep brand names, model numbers, units and technical abbreviations exactly as written (MC4, THHN, AWG, Victron, 120 V...).
- If a text is already in English, return it unchanged.
- Natural, concise, professional wording; no extra words, no explanations.
- Return ONLY a JSON array of strings, the same length and order as the input.

Input:
{texts}
"""


def _to_english(texts: list[str]) -> dict[str, str]:
    """{texto: traducción al inglés} con una sola llamada a la IA (ai/client.py), con caché
    por proceso. Si falla, devuelve lo que tenga en caché: el PDF nunca se bloquea por esto."""
    import json

    missing = sorted({t for t in texts if t and t.strip() and t not in _EN_CACHE})
    if missing:
        try:
            from ai.client import MODEL, get_client

            resp = get_client().messages.create(
                model=MODEL, max_tokens=1500,
                messages=[{"role": "user", "content": _EN_PROMPT.format(texts=json.dumps(missing, ensure_ascii=False))}],
            )
            raw = resp.content[0].text.strip()
            out = json.loads(raw[raw.index("["): raw.rindex("]") + 1])
            if isinstance(out, list) and len(out) == len(missing) and all(isinstance(x, str) and x.strip() for x in out):
                _EN_CACHE.update({src: dst.strip() for src, dst in zip(missing, out)})
        except Exception:  # noqa: BLE001 — una traducción es un extra, nunca un bloqueo
            pass
    return {t: _EN_CACHE[t] for t in texts if t in _EN_CACHE}


def _qty(v) -> str:
    if v is None:
        return ""
    f = float(v)
    return str(int(f)) if f.is_integer() else f"{f:,.2f}"


def build_context(blob: dict, proposal: dict, quote_str: str, version_date: str | None = None) -> dict:
    from wizard.state import get_asset_b64, get_bank_info, get_company_info

    lang = (blob.get("meta") or {}).get("language", "es")
    es = lang != "en"
    costs = compute(blob)["costs"]
    client = blob.get("client") or {}
    label_es, label_en = TYPE_LABELS.get(proposal.get("system_type") or "", TYPE_LABELS["otro"])
    d = version_date or date.today().strftime("%d/%m/%Y")
    if not es:
        p = d.split("/")
        d = f"{p[1]}/{p[0]}/{p[2]}" if len(p) == 3 else d
    co = get_company_info()
    bank = get_bank_info()
    project_label = proposal.get("project_label") or ""
    en_of: dict[str, str] = {}
    if not es:
        # Lo que no tiene texto propio en inglés (nombre del proyecto, líneas escritas solo en
        # español) se traduce automáticamente para que el PDF no mezcle idiomas.
        pending = [project_label]
        for li in costs["line_items"]:
            for k in ("item", "specs"):
                if (li.get(k) or "").strip() and (li.get(f"{k}_en") or li.get(k)) == li.get(k):
                    pending.append(li[k])
        en_of = _to_english(pending)
        project_label = en_of.get(project_label, project_label)

    def text(li, k):
        if es:
            return li.get(k)
        own = li.get(f"{k}_en")
        return own if own and own != li.get(k) else en_of.get(li.get(k) or "", li.get(k))

    def row(li, total):
        return {"item": text(li, "item"), "qty": _qty(li.get("qty")),
                "specs": text(li, "specs"), "total": _usd(total)}

    # El cargo de tarjeta va en su propia línea con su IVA incluido: el IVA de esa línea
    # es del cobro de ONVO, no de los servicios. Subtotal/IVA muestran solo los servicios.
    services = [li for li in costs["line_items"] if not li.get("card_fee") and has_content(li)]
    card_li = next((li for li in costs["line_items"] if li.get("card_fee")), None)
    items = [row(li, float(li.get("total") or 0)) for li in services]
    svc_sub = _r2(sum(float(li.get("total") or 0) for li in services))
    svc_iva = _r2(sum(_r2(float(li.get("total") or 0) * float(li.get("iva_pct") or 0)) for li in services))
    card_row = None
    if card_li:
        fee = float(card_li["total"])
        card_row = row(card_li, _r2(fee + _r2(fee * CARD_FEE_IVA)))  # mismo redondeo que compute()
        card_row["item"] += " (IVA incluido)" if es else " (VAT included)"
    return {
        "logo_b64": get_asset_b64("logo"),
        "signature_white_b64": get_asset_b64("signature_white"),
        "isotipo_white_b64": get_asset_b64("isotipo_white"),
        "quote_number": quote_str if quote_str and quote_str != "—" else "",
        "date": d,
        "client": {
            "name": client.get("name") or proposal.get("client_name") or "",
            "project": project_label,
            "location": client.get("location") or "",
        },
        "type_label": label_es if es else label_en,
        "intro": blob.get("intro") or "",
        "cost_items": items,
        "card_row": card_row,
        "subtotal_usd": _usd(svc_sub if card_row else costs["subtotal_usd"]),
        "iva_usd": _usd(svc_iva if card_row else costs["iva_usd"]),
        "show_iva": (svc_iva > 0) if card_row else True,
        "total_usd": _usd(costs["total_usd"]),
        "payment_notes": blob.get("notes") or [],
        "bank_local_lines": bank["bank_local_lines"] if es else bank["bank_local_lines_en"],
        "bank_intl_lines": bank["bank_intl_lines"] if es else bank["bank_intl_lines_en"],
        "company": {
            "contact_name": co.get("contact_name", ""),
            "contact_title": co.get("contact_title", "") if es else co.get("contact_title_en", co.get("contact_title", "")),
            "license": co.get("license", ""),
            "phone": co.get("phone", ""),
            "email": co.get("email", ""),
            "website": co.get("website", ""),
        },
        "validity_days": 15,
    }


def generate_pdf(blob: dict, proposal: dict, quote_str: str, version_date: str | None = None) -> bytes:
    import weasyprint
    from jinja2 import Environment, FileSystemLoader

    from proposals.generator import TEMPLATE_DIR

    lang = (blob.get("meta") or {}).get("language", "es")
    env = Environment(loader=FileSystemLoader(str(TEMPLATE_DIR)), autoescape=True)
    template = env.get_template(f"simple_{'en' if lang == 'en' else 'es'}.html")
    ctx = build_context(blob, proposal, quote_str, version_date)
    doc = weasyprint.HTML(string=template.render(**ctx), base_url=str(TEMPLATE_DIR)).render()
    if len(doc.pages) > 1:
        trial = weasyprint.HTML(string=template.render(compact=True, **ctx), base_url=str(TEMPLATE_DIR)).render()
        if len(trial.pages) == 1:
            doc = trial
    return doc.write_pdf()
