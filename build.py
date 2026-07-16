import json
import os
import time
import requests
from datetime import datetime, timezone

STRIPE_API_KEY = os.environ["STRIPE_API_KEY"]
API_BASE = "https://api.stripe.com/v1"


def get_api_key():
    return STRIPE_API_KEY


def paginated_get(path, params=None):
    params = dict(params or {})
    params["limit"] = 100
    starting_after = None
    while True:
        query = dict(params)
        if starting_after:
            query["starting_after"] = starting_after
        resp = requests.get(f"{API_BASE}/{path}", params=query, auth=(STRIPE_API_KEY, ""), timeout=30)
        resp.raise_for_status()
        data = resp.json()
        items = data["data"]
        for item in items:
            yield item
        if not data.get("has_more") or not items:
            break
        starting_after = items[-1]["id"]
        time.sleep(0.05)


def get_charge_failure_reason(charge_id):
    resp = requests.get(f"{API_BASE}/charges/{charge_id}", auth=(STRIPE_API_KEY, ""), timeout=30)
    resp.raise_for_status()
    charge = resp.json()
    outcome = charge.get("outcome") or {}
    return outcome.get("reason") or charge.get("failure_code") or "unknown"


PRODUCT_PLAN_MAP = {
    "prod_RgcmvB0Wbb9ed5": "Starter",
    "prod_RJ6gL3eBvyIfMu": "Premium",
    "prod_R2tpJ2G20xSuAs": "Premium",
    "prod_PLM7pqYHmbRzaY": "Premium",
    "prod_PLM7vqXtgJoFb4": "Premium",
    "prod_PLM77UTlvcyqWf": "Pro (legacy)",
    "prod_PTY0tU3E9MZaFZ": "Founders (legacy)",
    "prod_PLMEJvyYVMvW0e": "Founders_$ (legacy)",
    "prod_S0FAGjwHgXz0Ze": "SOFTWARE SAAS Pro (legacy)",
}
ADDON_PRODUCT_IDS = {"prod_R7Ay3itn0D00oO", "prod_Pgj1xPzsDin5rb"}
EXCLUDED_PRODUCT_NAME_PREFIXES = (
    "Biglietto", "Affiliati - Biglietto", "Affiliato -", "Professione Freedom Builder",
    "Rinnovo Freedom Builder University", "Freedom Builder University", "Freedom Builder - Acconto",
    "Freedom Builder Live", "Test", "Prodotto Test", "DEMO", "Workshop", "Workflow Pro", "WordPress",
    "Offerta MITO", "Acconto", "Sfida", "Freedom Builder AI - Interno", "Freedom White Lab",
)


def classify_product(product_id, product_name):
    if product_id in PRODUCT_PLAN_MAP:
        return PRODUCT_PLAN_MAP[product_id]
    if product_id in ADDON_PRODUCT_IDS:
        return None
    if product_name and product_name.startswith(EXCLUDED_PRODUCT_NAME_PREFIXES):
        return None
    return "NON CLASSIFICATO: " + (product_name or product_id)


def load_products():
    products = {}
    for p in paginated_get("products", {"active": "true"}):
        products[p["id"]] = p["name"]
    for p in paginated_get("products", {"active": "false"}):
        products[p["id"]] = p["name"]
    return products


def classify_subscription(sub, products):
    plan, unclassified = None, []
    for item in sub["items"]["data"]:
        price = item["price"]
        pid = price.get("product")
        pname = products.get(pid, pid)
        classified = classify_product(pid, pname)
        if classified is None:
            continue
        if classified.startswith("NON CLASSIFICATO"):
            unclassified.append(classified)
            continue
        if plan is None:
            plan = classified
    return plan or (unclassified[0] if unclassified else None)


def monthly_amount_eur(sub, products):
    for item in sub["items"]["data"]:
        price = item["price"]
        pid = price.get("product")
        pname = products.get(pid, pid)
        classified = classify_product(pid, pname)
        if classified is None or classified.startswith("NON CLASSIFICATO"):
            continue
        amount = price["unit_amount"] or 0
        interval = price["recurring"]["interval"]
        monthly = amount / 12 if interval == "year" else amount
        return round(monthly / 100, 2)
    return 0.0


def fetch_records():
    products = load_products()
    subs = list(paginated_get("subscriptions", {"status": "all"}))

    sub_records = []
    sub_id_to_plan = {}

    for sub in subs:
        plan = classify_subscription(sub, products)
        if plan is None or plan.startswith("NON CLASSIFICATO"):
            continue
        sub_id_to_plan[sub["id"]] = plan

        if sub["status"] in ("incomplete", "incomplete_expired"):
            continue

        sub_records.append({
            "p": plan,
            "c": sub["created"],
            "te": sub.get("trial_end"),
            "ca": sub.get("canceled_at"),
            "m": monthly_amount_eur(sub, products),
        })

    # Sospesi: query dedicata per stato, riusa la stessa classify_subscription usata per SUBS.
    sospesi_by_plan = {}
    for status in ("past_due", "unpaid"):
        for sub in paginated_get("subscriptions", {"status": status}):
            plan = classify_subscription(sub, products)
            if plan is None or plan.startswith("NON CLASSIFICATO"):
                continue
            sospesi_by_plan[plan] = sospesi_by_plan.get(plan, 0) + 1

    invoice_records = []
    for inv in paginated_get("invoices", {}):
        sub_id = inv.get("subscription")
        plan = sub_id_to_plan.get(sub_id)
        if plan is None:
            continue
        if inv["status"] == "paid" and inv.get("billing_reason") == "subscription_cycle":
            invoice_records.append({"p": plan, "c": inv["created"], "t": "r", "a": round((inv["amount_paid"] or 0) / 100, 2)})
        elif inv["status"] in ("open", "uncollectible") and inv.get("attempt_count", 0) >= 1:
            charge_id = inv.get("charge")
            reason = get_charge_failure_reason(charge_id) if charge_id else "unknown"
            invoice_records.append({"p": plan, "c": inv["created"], "t": "f", "a": 0, "fr": reason})
            time.sleep(0.02)

    return {
        "generated_at": datetime.now(tz=timezone.utc).isoformat(),
        "subs": sub_records,
        "invs": invoice_records,
        "sospesi": sospesi_by_plan,
    }


PLAN_ORDER = ['Starter', 'Premium', 'Pro (legacy)', 'Founders (legacy)', 'Founders_$ (legacy)', 'SOFTWARE SAAS Pro (legacy)']

PLAN_COLOR_VAR = {'Starter': '--series-starter', 'Premium': '--series-premium', 'Pro (legacy)': '--series-pro', 'Founders (legacy)': '--series-founders', 'Founders_$ (legacy)': '--series-founders-usd', 'SOFTWARE SAAS Pro (legacy)': '--series-saas-pro'}

PLAN_OPTIONS_HTML = '<option value="all">Tutti i piani</option>\n      <option value="Starter">Starter</option>\n      <option value="Premium">Premium</option>\n      <option value="Pro (legacy)">Pro (legacy)</option>\n      <option value="Founders (legacy)">Founders (legacy)</option>\n      <option value="Founders_$ (legacy)">Founders_$ (legacy)</option>\n      <option value="SOFTWARE SAAS Pro (legacy)">SOFTWARE SAAS Pro (legacy)</option>'

PLAN_LEGEND_HTML = '    <span class="legend-item"><span class="legend-swatch" style="background:var(--series-starter)"></span>Starter</span>\n    <span class="legend-item"><span class="legend-swatch" style="background:var(--series-premium)"></span>Premium</span>\n    <span class="legend-item"><span class="legend-swatch" style="background:var(--series-pro)"></span>Pro (legacy)</span>\n    <span class="legend-item"><span class="legend-swatch" style="background:var(--series-founders)"></span>Founders (legacy)</span>\n    <span class="legend-item"><span class="legend-swatch" style="background:var(--series-founders-usd)"></span>Founders_$ (legacy)</span>\n    <span class="legend-item"><span class="legend-swatch" style="background:var(--series-saas-pro)"></span>SOFTWARE SAAS Pro (legacy)</span>'

CSS = '\n.viz-root {\n  color-scheme: light;\n  \n  --surface-1: #fcfcfb; --page: #f9f9f7; --text-primary: #0b0b0b; --text-secondary: #52514e;\n  --text-muted: #898781; --gridline: #e1e0d9; --baseline: #c3c2b7; --border: rgba(11,11,11,0.10);\n  --series-starter: #2a78d6; --series-premium: #1baf7a; --series-pro: #eda100; --series-founders: #008300;\n  --series-founders-usd: #e87ba4; --series-saas-pro: #eb6834;\n  --series-abbandoni: #e34948; --series-total: #4a3aa7; --status-critical: #d03b3b; --hover-wash: rgba(11,11,11,0.05);\n  --delta-good: #006300;\n\n  font-family: system-ui, -apple-system, "Segoe UI", sans-serif;\n  background: var(--page); color: var(--text-primary);\n  padding: 32px; max-width: 1080px; margin: 0 auto;\n}\n@media (prefers-color-scheme: dark) {\n  :root:where(:not([data-theme="light"])) .viz-root { \n    color-scheme: dark; --surface-1: #1a1a19; --page: #0d0d0d; --text-primary: #ffffff; --text-secondary: #c3c2b7;\n    --text-muted: #898781; --gridline: #2c2c2a; --baseline: #383835; --border: rgba(255,255,255,0.10);\n    --series-starter: #3987e5; --series-premium: #199e70; --series-pro: #c98500; --series-founders: #008300;\n    --series-founders-usd: #d55181; --series-saas-pro: #d95926;\n    --series-abbandoni: #e66767; --series-total: #9085e9; --status-critical: #d03b3b; --hover-wash: rgba(255,255,255,0.06);\n    --delta-good: #0ca30c;\n }\n}\n:root[data-theme="dark"] .viz-root { \n    color-scheme: dark; --surface-1: #1a1a19; --page: #0d0d0d; --text-primary: #ffffff; --text-secondary: #c3c2b7;\n    --text-muted: #898781; --gridline: #2c2c2a; --baseline: #383835; --border: rgba(255,255,255,0.10);\n    --series-starter: #3987e5; --series-premium: #199e70; --series-pro: #c98500; --series-founders: #008300;\n    --series-founders-usd: #d55181; --series-saas-pro: #d95926;\n    --series-abbandoni: #e66767; --series-total: #9085e9; --status-critical: #d03b3b; --hover-wash: rgba(255,255,255,0.06);\n    --delta-good: #0ca30c;\n }\n\nh1 { font-size: 22px; margin: 0 0 4px; }\n.subtitle { color: var(--text-secondary); font-size: 13px; margin: 0 0 20px; }\n\n.filter-bar { display: flex; gap: 10px; align-items: flex-start; margin-bottom: 24px; flex-wrap: wrap; }\n.filter-control { position: relative; }\n.filter-button, select.filter-select {\n  font: inherit; font-size: 13px; background: var(--surface-1); color: var(--text-primary);\n  border: 1px solid var(--border); border-radius: 8px; padding: 8px 12px; cursor: pointer;\n}\n.filter-button { display: flex; align-items: center; gap: 6px; }\n.chevron { color: var(--text-muted); font-size: 11px; }\n.filter-dropdown {\n  position: absolute; top: calc(100% + 4px); left: 0; z-index: 10; min-width: 240px;\n  background: var(--surface-1); border: 1px solid var(--border); border-radius: 10px;\n  box-shadow: 0 8px 24px rgba(0,0,0,0.12); padding: 6px;\n}\n.filter-dropdown[hidden] { display: none; }\n.filter-preset-row {\n  display: flex; align-items: center; gap: 8px; padding: 7px 10px; border-radius: 6px;\n  font-size: 13px; cursor: pointer; color: var(--text-primary);\n}\n.filter-preset-row:hover { background: var(--hover-wash); }\n.filter-preset-row .check { width: 16px; font-weight: 700; visibility: hidden; }\n.filter-preset-row.selected .check { visibility: visible; }\n.filter-custom-range { margin-top: 6px; padding-top: 8px; border-top: 1px solid var(--border); padding-left: 4px; padding-right: 4px; }\n.filter-custom-label { font-size: 11px; color: var(--text-muted); margin-bottom: 6px; }\n.filter-custom-range input[type=date] {\n  font: inherit; font-size: 12px; border: 1px solid var(--border); border-radius: 6px; padding: 5px 6px;\n  background: var(--page); color: var(--text-primary); width: 118px;\n}\n.filter-custom-range button {\n  font: inherit; font-size: 12px; margin-top: 6px; background: var(--text-primary); color: var(--page);\n  border: none; border-radius: 6px; padding: 6px 10px; cursor: pointer;\n}\n.filter-error { font-size: 11px; color: var(--status-critical); margin-top: 6px; }\n.filter-error[hidden] { display: none; }\n\n.section-label { font-size: 12px; color: var(--text-muted); text-transform: uppercase; letter-spacing: .04em; margin: 0 0 10px; }\n.stat-section { display: flex; gap: 16px; align-items: stretch; margin-bottom: 28px; flex-wrap: wrap; }\n.stat-help { flex: 1 1 220px; max-width: 260px; background: var(--surface-1); border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; }\n.stat-help-title { font-size: 12px; font-weight: 600; color: var(--text-primary); margin: 0 0 8px; }\n.stat-help ul { margin: 0; padding-left: 16px; }\n.stat-help li { font-size: 12px; color: var(--text-secondary); line-height: 1.5; margin-bottom: 7px; }\n.stat-help li:last-child { margin-bottom: 0; }\n.stat-help b { color: var(--text-primary); }\n.stat-grid { flex: 3 1 480px; display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; margin-bottom: 0; align-content: start; }\n.stat-tile { background: var(--surface-1); border: 1px solid var(--border); border-radius: 10px; padding: 16px; }\n.stat-label { font-size: 12px; color: var(--text-secondary); margin-bottom: 6px; }\n.stat-value { font-size: 26px; font-weight: 600; }\n.stat-sub { font-size: 12px; color: var(--text-muted); margin-top: 4px; }\n\n.panel { background: var(--surface-1); border: 1px solid var(--border); border-radius: 10px; padding: 20px; margin-bottom: 24px; }\n.panel h2 { font-size: 15px; margin: 0 0 4px; }\n.panel .panel-note { font-size: 12px; color: var(--text-muted); margin: 0 0 16px; }\n.chart-svg { width: 100%; height: auto; overflow: visible; }\n.gridline { stroke: var(--gridline); stroke-width: 1; }\n.baseline { stroke: var(--baseline); stroke-width: 1; }\n.axis-label { fill: var(--text-muted); font-size: 11px; }\n.bar-label { fill: var(--text-secondary); font-size: 11px; }\n.end-label { font-size: 12px; font-weight: 600; }\n.line { stroke-width: 2; }\n.area { opacity: 0.12; }\n.dot-ring { stroke: var(--surface-1); stroke-width: 2; }\n.legend { display: flex; gap: 16px; margin-bottom: 12px; font-size: 12px; color: var(--text-secondary); flex-wrap: wrap; }\n.legend-item { display: flex; align-items: center; gap: 6px; }\n.legend-swatch { width: 10px; height: 10px; border-radius: 2px; }\ntable { width: 100%; border-collapse: collapse; font-size: 13px; }\nth, td { text-align: left; padding: 6px 10px; border-bottom: 1px solid var(--border); }\nth { color: var(--text-muted); font-weight: 500; }\ntd.num { text-align: right; font-variant-numeric: tabular-nums; }\n.warn-icon { color: var(--status-critical); }\n.footer-note { font-size: 12px; color: var(--text-muted); margin-top: 8px; line-height: 1.5; }\n\n.bar { cursor: pointer; transition: filter .08s ease; }\n.bar:hover { filter: brightness(1.18); }\n.hover-capture { fill: transparent; cursor: crosshair; }\n.crosshair-line { stroke: var(--baseline); stroke-width: 1; pointer-events: none; }\n.crosshair-dot { stroke: var(--surface-1); stroke-width: 2; pointer-events: none; }\n.area-segment { cursor: pointer; }\n.viz-tooltip {\n  position: fixed; z-index: 1000; pointer-events: none; background: var(--text-primary); color: var(--page);\n  border-radius: 8px; padding: 8px 10px; font-size: 12px; line-height: 1.5; box-shadow: 0 6px 20px rgba(0,0,0,.2);\n  max-width: 240px;\n}\n.viz-tooltip[hidden] { display: none; }\n.viz-tooltip .tt-title { color: var(--text-muted); font-size: 11px; margin-bottom: 4px; }\n.viz-tooltip .tt-row { display: flex; align-items: center; gap: 6px; justify-content: space-between; }\n.viz-tooltip .tt-key { display: flex; align-items: center; gap: 6px; color: var(--page); opacity: .85; }\n.viz-tooltip .tt-swatch { width: 10px; height: 2px; border-radius: 1px; display: inline-block; }\n.viz-tooltip .tt-value { font-weight: 700; font-variant-numeric: tabular-nums; }\n\n.stat-delta { font-size: 11px; margin-top: 4px; font-weight: 600; min-height: 14px; }\n.stat-delta-good { color: var(--delta-good); }\n.stat-delta-bad { color: var(--status-critical); }\n.stat-delta-flat { color: var(--text-muted); font-weight: 400; }\n'

JS_ENGINE = '\nconst IT_MONTHS = ["Gen","Feb","Mar","Apr","Mag","Giu","Lug","Ago","Set","Ott","Nov","Dic"];\nconst PLAN_ORDER = ["Starter","Premium","Pro (legacy)","Founders (legacy)","Founders_$ (legacy)","SOFTWARE SAAS Pro (legacy)"];\nconst PLAN_SHORT_NAME = {\n  "Starter":"Starter", "Premium":"Premium", "Pro (legacy)":"Pro", "Founders (legacy)":"Founders",\n  "Founders_$ (legacy)":"Founders_$", "SOFTWARE SAAS Pro (legacy)":"SaaS Pro"\n};\nconst PLAN_COLOR_VAR = {\n  "Starter":"--series-starter", "Premium":"--series-premium", "Pro (legacy)":"--series-pro",\n  "Founders (legacy)":"--series-founders", "Founders_$ (legacy)":"--series-founders-usd",\n  "SOFTWARE SAAS Pro (legacy)":"--series-saas-pro"\n};\nfunction emptyPlanMap(){ const o = {}; PLAN_ORDER.forEach(p => o[p] = 0); return o; }\n\nconst FAILURE_REASON_LABELS = {\n  insufficient_funds: "Fondi insufficienti",\n  card_declined: "Carta rifiutata (generico)",\n  generic_decline: "Rifiuto generico",\n  expired_card: "Carta scaduta",\n  incorrect_cvc: "CVC errato",\n  processing_error: "Errore di elaborazione",\n  lost_card: "Carta segnalata smarrita",\n  stolen_card: "Carta segnalata rubata",\n  do_not_honor: "Rifiuto della banca (do not honor)",\n  fraudulent: "Segnalata come fraudolenta",\n  invalid_account: "Conto non valido",\n  pickup_card: "Carta da ritirare (banca)",\n  restricted_card: "Carta con restrizioni",\n  issuer_not_available: "Emittente non raggiungibile",\n  try_again_later: "Riprova più tardi (temporaneo)",\n  transaction_not_allowed: "Transazione non consentita dalla banca",\n  incorrect_number: "Numero carta errato",\n  partner_insufficient_funds: "Fondi insufficienti (processore terzo)",\n  authentication_required: "Autenticazione richiesta (3D Secure non completata)",\n  link_connection_closed: "Connessione interrotta durante il pagamento",\n  previously_declined_do_not_retry: "Già rifiutata in precedenza (banca ha bloccato nuovi tentativi)",\n  unknown: "Sconosciuto",\n};\n\nfunction fmtEur(v){ return "€" + Math.round(v).toLocaleString("it-IT"); }\nfunction fmtInt(v){ return Math.round(v).toLocaleString("it-IT"); }\nfunction fmtPct(v){ return v.toFixed(1) + "%"; }\n\nfunction computeFailureReasons(startTs, endTs, invs){\n  const counts = {};\n  let total = 0;\n  for (const inv of invs){\n    if (inv.t !== "f") continue;\n    if (inv.c < startTs || inv.c >= endTs) continue;\n    const reason = inv.fr || "unknown";\n    counts[reason] = (counts[reason] || 0) + 1;\n    total++;\n  }\n  return {counts, total};\n}\nfunction computeChurnReasons(startTs, endTs, entries){\n  const counts = {};\n  let total = 0;\n  for (const e of entries){\n    if (e.date_ts < startTs || e.date_ts >= endTs) continue;\n    counts[e.category] = (counts[e.category] || 0) + 1;\n    total++;\n  }\n  return {counts, total};\n}\nfunction formatDateIt(ts){ const d=new Date(ts*1000); return String(d.getUTCDate()).padStart(2,"0")+"/"+String(d.getUTCMonth()+1).padStart(2,"0")+"/"+d.getUTCFullYear(); }\nfunction formatDateTimeIt(iso){\n  const d = new Date(iso);\n  const dd = String(d.getUTCDate()).padStart(2,"0");\n  const mm = String(d.getUTCMonth()+1).padStart(2,"0");\n  const hh = String(d.getUTCHours()).padStart(2,"0");\n  const mi = String(d.getUTCMinutes()).padStart(2,"0");\n  return `${dd}/${mm}/${d.getUTCFullYear()} alle ${hh}:${mi} UTC`;\n}\ndocument.getElementById("generated-at-label").textContent = formatDateTimeIt(GENERATED_AT);\n\n// Controllo non bloccante: abbonamenti con stessa data di creazione, piano e importo\n// sono probabili duplicati (es. doppio invio webhook) - solo da verificare a mano.\n(function checkDuplicateSubs(){\n  const seen = new Map();\n  const dupes = [];\n  for (const s of SUBS){\n    const key = s.c + "|" + s.p + "|" + s.m;\n    if (seen.has(key)) dupes.push({key, first: seen.get(key), second: s});\n    else seen.set(key, s);\n  }\n  if (dupes.length){\n    console.warn(`[dashboard] Trovati ${dupes.length} possibili abbonamenti duplicati (stessa data creazione, piano e importo mensile) - verificare a mano:`, dupes);\n  }\n})();\n\nfunction startOfDayTs(ts){ const d=new Date(ts*1000); return Date.UTC(d.getUTCFullYear(),d.getUTCMonth(),d.getUTCDate())/1000; }\n\nlet state = { preset: "12m", customStart: null, customEnd: null, plan: "all" };\n\nfunction getSelectedRange(){\n  const now = Math.floor(Date.now()/1000);\n  switch(state.preset){\n    case "today": return {startTs: startOfDayTs(now), endTs: now, label: "Oggi"};\n    case "7d": return {startTs: now-7*86400, endTs: now, label: "Ultimi 7 giorni"};\n    case "30d": return {startTs: now-30*86400, endTs: now, label: "Ultimi 30 giorni"};\n    case "90d": return {startTs: now-90*86400, endTs: now, label: "Ultimi 90 giorni"};\n    case "month": { const d=new Date(now*1000); const start=Date.UTC(d.getUTCFullYear(),d.getUTCMonth(),1)/1000; return {startTs:start, endTs:now, label:"Mese corrente"}; }\n    case "12m": return {startTs: now-365*86400, endTs: now, label: "Ultimi 12 mesi"};\n    case "all": { const minC = SUBS.length ? Math.min(...SUBS.map(s=>s.c)) : now-365*86400; return {startTs:minC, endTs:now, label:"Da sempre"}; }\n    case "custom": return {startTs: state.customStart, endTs: state.customEnd + 86400, label: formatDateIt(state.customStart) + " – " + formatDateIt(state.customEnd)};\n    default: return {startTs: now-365*86400, endTs: now, label: "Ultimi 12 mesi"};\n  }\n}\n\nfunction pickGranularity(startTs, endTs){\n  const days = (endTs-startTs)/86400;\n  if (days <= 31) return "day";\n  if (days <= 210) return "week";\n  return "month";\n}\n\nfunction bucketStartOf(ts, gran){\n  const d = new Date(ts*1000);\n  if (gran === "day") return Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate())/1000;\n  if (gran === "week"){ const dow=(d.getUTCDay()+6)%7; const base=Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate())/1000; return base - dow*86400; }\n  return Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), 1)/1000;\n}\nfunction nextBucket(ts, gran){\n  if (gran === "day") return ts + 86400;\n  if (gran === "week") return ts + 7*86400;\n  const d = new Date(ts*1000);\n  return Date.UTC(d.getUTCFullYear(), d.getUTCMonth()+1, 1)/1000;\n}\nfunction bucketLabel(ts, gran){\n  const d = new Date(ts*1000);\n  if (gran === "month") return IT_MONTHS[d.getUTCMonth()] + " " + String(d.getUTCFullYear()).slice(2);\n  return String(d.getUTCDate()).padStart(2,"0") + "/" + String(d.getUTCMonth()+1).padStart(2,"0");\n}\nfunction buildBuckets(startTs, endTs, gran){\n  let cur = bucketStartOf(startTs, gran);\n  const buckets = [];\n  let guard = 0;\n  while (cur < endTs && guard < 2000){\n    const next = nextBucket(cur, gran);\n    buckets.push({start: cur, end: next, label: bucketLabel(cur, gran)});\n    cur = next; guard++;\n  }\n  if (buckets.length === 0) buckets.push({start: startTs, end: endTs, label: bucketLabel(startTs, gran)});\n  return buckets;\n}\nfunction idxForTs(ts, buckets){\n  if (!buckets.length) return -1;\n  if (ts < buckets[0].start || ts >= buckets[buckets.length-1].end) return -1;\n  let lo=0, hi=buckets.length-1;\n  while (lo < hi){ const mid=(lo+hi)>>1; if (ts < buckets[mid].end) hi=mid; else lo=mid+1; }\n  return lo;\n}\n\nfunction filterByPlan(arr, plan){ return plan === "all" ? arr : arr.filter(x => x.p === plan); }\n\nfunction asOf(dateTs, subs){\n  const byPlanAttivi=emptyPlanMap(), byPlanTrial=emptyPlanMap();\n  const byPlanCanc=emptyPlanMap(), byPlanMrr=emptyPlanMap();\n  let attivi=0, trial=0, cancellati=0, mrr=0;\n  for (const s of subs){\n    if (s.c > dateTs) continue;\n    if (s.ca != null && s.ca <= dateTs){ cancellati++; byPlanCanc[s.p]++; continue; }\n    if (s.te != null && s.te > dateTs){ trial++; byPlanTrial[s.p]++; continue; }\n    attivi++; byPlanAttivi[s.p]++; mrr += s.m; byPlanMrr[s.p] += s.m;\n  }\n  return {attivi, trial, cancellati, mrr, byPlanAttivi, byPlanTrial, byPlanCanc, byPlanMrr};\n}\n\nfunction computeSeries(startTs, endTs, subs, invs){\n  const gran = pickGranularity(startTs, endTs);\n  const buckets = buildBuckets(startTs, endTs, gran);\n  const n = buckets.length;\n  const nuovi = new Array(n).fill(0), abbandoni = new Array(n).fill(0);\n  const rinnoviCount = new Array(n).fill(0), rinnoviAmt = new Array(n).fill(0), falliti = new Array(n).fill(0);\n  const nuoviTrial = new Array(n).fill(0), nuoviPaganti = new Array(n).fill(0), trialConvertiti = new Array(n).fill(0);\n  const attiviSnap = new Array(n).fill(0), mrrSnap = new Array(n).fill(0);\n\n  for (const s of subs){\n    if (s.c >= startTs && s.c < endTs){\n      const i = idxForTs(s.c, buckets);\n      if (i >= 0){ nuovi[i]++; if (s.te != null) nuoviTrial[i]++; else nuoviPaganti[i]++; }\n    }\n    if (s.ca != null && s.ca >= startTs && s.ca < endTs){\n      const i = idxForTs(s.ca, buckets);\n      if (i >= 0) abbandoni[i]++;\n    }\n    if (s.te != null && s.te >= startTs && s.te < endTs && (s.ca == null || s.ca > s.te)){\n      const i = idxForTs(s.te, buckets);\n      if (i >= 0) trialConvertiti[i]++;\n    }\n  }\n  for (const inv of invs){\n    if (inv.c < startTs || inv.c >= endTs) continue;\n    const i = idxForTs(inv.c, buckets);\n    if (i < 0) continue;\n    if (inv.t === "r"){ rinnoviCount[i]++; rinnoviAmt[i] += inv.a; }\n    else if (inv.t === "f"){ falliti[i]++; }\n  }\n  for (let i=0; i<n; i++){\n    const snap = asOf(buckets[i].end - 1, subs);\n    attiviSnap[i] = snap.attivi;\n    mrrSnap[i] = snap.mrr;\n  }\n\n  // churn rate mensile: granularità sempre forzata a "month", indipendente da `gran`,\n  // perché il churn giornaliero/settimanale è troppo rumoroso per essere leggibile\n  const churnBuckets = buildBuckets(startTs, endTs, "month");\n  const churnRatePct = churnBuckets.map(b => {\n    let abbandoniInBucket = 0;\n    for (const s of subs){ if (s.ca != null && s.ca >= b.start && s.ca < b.end) abbandoniInBucket++; }\n    const attiviAtStart = asOf(b.start - 1, subs).attivi;\n    return attiviAtStart > 0 ? (abbandoniInBucket / attiviAtStart) * 100 : 0;\n  });\n\n  return {buckets, gran, nuovi, abbandoni, rinnoviCount, rinnoviAmt, falliti, nuoviTrial, nuoviPaganti, trialConvertiti, attiviSnap, mrrSnap, churnBuckets, churnRatePct};\n}\n\n// ---------- SVG chart builders ----------\n\nfunction niceMax(v){\n  if (v <= 0) return 1;\n  const magnitude = Math.pow(10, Math.floor(Math.log10(v)));\n  let m = Math.ceil(v / magnitude) * magnitude;\n  if (m < v * 1.05) m += magnitude;\n  return m;\n}\n\n// ---------- tooltip ----------\n\nlet tooltipEl = null;\nfunction tipShow(clientX, clientY, titleText, rows){\n  if (!tooltipEl) tooltipEl = document.getElementById("viz-tooltip");\n  tooltipEl.innerHTML = "";\n  if (titleText){\n    const t = document.createElement("div");\n    t.className = "tt-title";\n    t.textContent = titleText;\n    tooltipEl.appendChild(t);\n  }\n  rows.forEach(r => {\n    const row = document.createElement("div");\n    row.className = "tt-row";\n    const key = document.createElement("span");\n    key.className = "tt-key";\n    if (r.colorVar){\n      const sw = document.createElement("span");\n      sw.className = "tt-swatch";\n      sw.style.background = `var(${r.colorVar})`;\n      key.appendChild(sw);\n    }\n    const kt = document.createElement("span");\n    kt.textContent = r.name;\n    key.appendChild(kt);\n    row.appendChild(key);\n    const val = document.createElement("span");\n    val.className = "tt-value";\n    val.textContent = r.value;\n    row.appendChild(val);\n    tooltipEl.appendChild(row);\n  });\n  const pad = 14;\n  tooltipEl.style.left = (clientX + pad) + "px";\n  tooltipEl.style.top = (clientY + pad) + "px";\n  tooltipEl.hidden = false;\n  requestAnimationFrame(() => {\n    const rect = tooltipEl.getBoundingClientRect();\n    if (rect.right > window.innerWidth) tooltipEl.style.left = Math.max(4, clientX - rect.width - pad) + "px";\n    if (rect.bottom > window.innerHeight) tooltipEl.style.top = Math.max(4, clientY - rect.height - pad) + "px";\n  });\n}\nfunction tipHide(){ if (tooltipEl) tooltipEl.hidden = true; }\n\nconst chartMeta = {};\n\nfunction hideCrosshair(container){\n  const cross = container.querySelector(".crosshair-line");\n  if (cross) cross.style.display = "none";\n  container.querySelectorAll(".crosshair-dot").forEach(d => { d.style.display = "none"; });\n}\n\nfunction setupBarHover(containerId){\n  const container = document.getElementById(containerId);\n  container.addEventListener("pointermove", (e) => {\n    const bar = e.target.closest(".bar");\n    if (!bar){ tipHide(); return; }\n    tipShow(e.clientX, e.clientY, bar.dataset.tipGroup || null, [\n      {name: bar.dataset.tipName, value: bar.dataset.tipValue, colorVar: bar.dataset.tipColor || null}\n    ]);\n  });\n  container.addEventListener("pointerleave", tipHide);\n}\n\nfunction setupLineHover(containerId){\n  const container = document.getElementById(containerId);\n  container.addEventListener("pointermove", (e) => {\n    const meta = chartMeta[containerId];\n    const capture = e.target.closest(".hover-capture");\n    if (!meta || !capture){ tipHide(); hideCrosshair(container); return; }\n    const svg = capture.ownerSVGElement;\n    const pt = svg.createSVGPoint();\n    pt.x = e.clientX; pt.y = e.clientY;\n    const p = pt.matrixTransform(svg.getScreenCTM().inverse());\n    let idx = Math.round((p.x - meta.padLeft) / meta.stepX);\n    idx = Math.max(0, Math.min(meta.n - 1, idx));\n    const x = meta.padLeft + idx * meta.stepX;\n    const cross = container.querySelector(".crosshair-line");\n    if (cross){ cross.setAttribute("x1", x); cross.setAttribute("x2", x); cross.style.display = "block"; }\n    const dots = container.querySelectorAll(".crosshair-dot");\n    const rows = meta.seriesDefs.map((sd, si) => {\n      const v = sd.values[idx];\n      const y = meta.padTop + meta.plotH - (meta.yMax ? (v / meta.yMax) * meta.plotH : 0);\n      const dot = dots[si];\n      if (dot){ dot.setAttribute("cx", x); dot.setAttribute("cy", y); dot.style.display = "block"; }\n      return {name: sd.name, value: meta.valueFmt(v), colorVar: sd.colorVar};\n    });\n    tipShow(e.clientX, e.clientY, meta.buckets[idx].label, rows);\n  });\n  container.addEventListener("pointerleave", () => { tipHide(); hideCrosshair(container); });\n}\n\nfunction setupAreaHover(containerId){\n  const container = document.getElementById(containerId);\n  container.addEventListener("pointermove", (e) => {\n    const meta = chartMeta[containerId];\n    const capture = e.target.closest(".hover-capture");\n    if (!meta || !capture){ tipHide(); hideCrosshair(container); return; }\n    const svg = capture.ownerSVGElement;\n    const pt = svg.createSVGPoint();\n    pt.x = e.clientX; pt.y = e.clientY;\n    const p = pt.matrixTransform(svg.getScreenCTM().inverse());\n    let idx = Math.round((p.x - meta.padLeft) / meta.stepX);\n    idx = Math.max(0, Math.min(meta.n - 1, idx));\n    const x = meta.padLeft + idx * meta.stepX;\n    const cross = container.querySelector(".crosshair-line");\n    if (cross){ cross.setAttribute("x1", x); cross.setAttribute("x2", x); cross.style.display = "block"; }\n    let cum = 0;\n    const rows = meta.seriesNames.map(sname => {\n      const v = meta.seriesValues[sname][idx];\n      cum += v;\n      return {name: sname, value: fmtInt(v), colorVar: PLAN_COLOR_VAR[sname] || "--text-muted"};\n    });\n    rows.push({name: "Totale", value: fmtInt(cum)});\n    tipShow(e.clientX, e.clientY, meta.buckets[idx].label, rows);\n  });\n  container.addEventListener("pointerleave", () => { tipHide(); hideCrosshair(container); });\n}\n\nfunction groupedBarChart(groups, seriesNames, seriesValues, height){\n  height = height || 280;\n  const width = 720, padLeft=40, padRight=20, padTop=20, padBottom=40;\n  const plotW = width-padLeft-padRight, plotH = height-padTop-padBottom;\n  let maxVal = 0;\n  for (const s of seriesNames) for (const v of seriesValues[s]) maxVal = Math.max(maxVal, v);\n  const yMax = niceMax(maxVal);\n  const nGroups = groups.length, nSeries = seriesNames.length;\n  const groupW = plotW / nGroups;\n  const barW = Math.min(24, (groupW - 16) / nSeries);\n  const gap = 2;\n  let svg = `<svg viewBox="0 0 ${width} ${height}" class="chart-svg" role="img">`;\n  [0, 0.5, 1.0].forEach(frac => {\n    const y = padTop + plotH*(1-frac);\n    const val = Math.round(yMax*frac);\n    svg += `<line x1="${padLeft}" y1="${y.toFixed(1)}" x2="${width-padRight}" y2="${y.toFixed(1)}" class="gridline"/>`;\n    svg += `<text x="${padLeft-8}" y="${(y+4).toFixed(1)}" class="axis-label" text-anchor="end">${fmtInt(val)}</text>`;\n  });\n  groups.forEach((group, gi) => {\n    const gx = padLeft + gi*groupW;\n    const totalBarsW = barW*nSeries;\n    const startX = gx + (groupW-totalBarsW)/2;\n    seriesNames.forEach((sname, si) => {\n      const val = seriesValues[sname][gi];\n      const barH = yMax ? (val/yMax)*plotH : 0;\n      const x = startX + si*barW;\n      const y = padTop + plotH - barH;\n      const colorVar = PLAN_COLOR_VAR[sname] || "--text-muted";\n      svg += `<rect x="${(x+gap/2).toFixed(1)}" y="${y.toFixed(1)}" width="${(barW-gap).toFixed(1)}" height="${Math.max(barH,0).toFixed(1)}" rx="4" class="bar" style="fill:var(${colorVar})" data-tip-name="${sname}" data-tip-group="${group}" data-tip-value="${fmtInt(val)}" data-tip-color="${colorVar}"></rect>`;\n      if (val > 0) svg += `<text x="${(x+barW/2).toFixed(1)}" y="${(y-4).toFixed(1)}" class="bar-label" text-anchor="middle">${fmtInt(val)}</text>`;\n    });\n    svg += `<text x="${(gx+groupW/2).toFixed(1)}" y="${height-14}" class="axis-label" text-anchor="middle">${group}</text>`;\n  });\n  svg += `<line x1="${padLeft}" y1="${padTop+plotH}" x2="${width-padRight}" y2="${padTop+plotH}" class="baseline"/>`;\n  svg += "</svg>";\n  return svg;\n}\n\nfunction lineChart(buckets, seriesDefs, height, valueFmt){\n  height = height || 260; valueFmt = valueFmt || fmtInt;\n  const width = 760, padLeft=44, padRight=64, padTop=20, padBottom=34;\n  const plotW = width-padLeft-padRight, plotH = height-padTop-padBottom;\n  let maxVal = 0;\n  for (const sd of seriesDefs) for (const v of sd.values) maxVal = Math.max(maxVal, v);\n  const yMax = niceMax(maxVal);\n  const n = buckets.length;\n  const stepX = plotW / Math.max(1, n-1);\n  const xy = (i, v) => [padLeft + i*stepX, padTop + plotH - (yMax ? (v/yMax)*plotH : 0)];\n  let svg = `<svg viewBox="0 0 ${width} ${height}" class="chart-svg" role="img">`;\n  [0,0.5,1.0].forEach(frac => {\n    const y = padTop + plotH*(1-frac);\n    const val = Math.round(yMax*frac);\n    svg += `<line x1="${padLeft}" y1="${y.toFixed(1)}" x2="${width-padRight}" y2="${y.toFixed(1)}" class="gridline"/>`;\n    svg += `<text x="${padLeft-8}" y="${(y+4).toFixed(1)}" class="axis-label" text-anchor="end">${valueFmt(val)}</text>`;\n  });\n  const labelEvery = Math.max(1, Math.floor(n/6));\n  buckets.forEach((b,i) => { if (i % labelEvery === 0 || i === n-1){ const [x] = xy(i,0); svg += `<text x="${x.toFixed(1)}" y="${height-10}" class="axis-label" text-anchor="middle">${b.label}</text>`; } });\n  seriesDefs.forEach(sd => {\n    const pts = sd.values.map((v,i) => xy(i,v));\n    const path = "M " + pts.map(p => `${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join(" L ");\n    svg += `<path d="${path}" class="line" style="stroke:var(${sd.colorVar})" fill="none"/>`;\n    if (sd.area){\n      const [firstX] = pts[0]; const [lastX] = pts[pts.length-1]; const baseY = padTop+plotH;\n      const areaPath = path + ` L ${lastX.toFixed(1)} ${baseY.toFixed(1)} L ${firstX.toFixed(1)} ${baseY.toFixed(1)} Z`;\n      svg += `<path d="${areaPath}" class="area" style="fill:var(${sd.colorVar})" stroke="none"/>`;\n    }\n    pts.forEach((p) => { svg += `<circle cx="${p[0].toFixed(1)}" cy="${p[1].toFixed(1)}" r="4" style="fill:var(${sd.colorVar})" class="dot-ring"></circle>`; });\n    const [lx,ly] = pts[pts.length-1];\n    svg += `<text x="${(lx+8).toFixed(1)}" y="${(ly+4).toFixed(1)}" class="end-label" style="fill:var(${sd.colorVar})">${sd.name}</text>`;\n  });\n  svg += `<line x1="${padLeft}" y1="${padTop+plotH}" x2="${width-padRight}" y2="${padTop+plotH}" class="baseline"/>`;\n  svg += `<line class="crosshair-line" x1="${padLeft}" y1="${padTop}" x2="${padLeft}" y2="${padTop+plotH}" style="display:none"/>`;\n  seriesDefs.forEach(sd => { svg += `<circle class="crosshair-dot" r="6" style="fill:var(${sd.colorVar});display:none"/>`; });\n  svg += `<rect class="hover-capture" x="${padLeft}" y="${padTop}" width="${plotW}" height="${plotH}"/>`;\n  svg += "</svg>";\n  return {svg, meta: {padLeft, stepX, padTop, plotH, yMax, n, buckets, seriesDefs, valueFmt}};\n}\n\nfunction singleBarChart(buckets, values, colorVar, seriesName, height, valueFmt){\n  height = height || 240; valueFmt = valueFmt || fmtInt;\n  const width = 760, padLeft=44, padRight=20, padTop=20, padBottom=34;\n  const plotW = width-padLeft-padRight, plotH = height-padTop-padBottom;\n  const yMax = niceMax(Math.max(...values, 0));\n  const n = buckets.length;\n  const barSlot = plotW / n;\n  const barW = Math.min(24, barSlot-6);\n  let svg = `<svg viewBox="0 0 ${width} ${height}" class="chart-svg" role="img">`;\n  [0,0.5,1.0].forEach(frac => {\n    const y = padTop + plotH*(1-frac);\n    const val = Math.round(yMax*frac);\n    svg += `<line x1="${padLeft}" y1="${y.toFixed(1)}" x2="${width-padRight}" y2="${y.toFixed(1)}" class="gridline"/>`;\n    svg += `<text x="${padLeft-8}" y="${(y+4).toFixed(1)}" class="axis-label" text-anchor="end">${valueFmt(val)}</text>`;\n  });\n  const labelEvery = Math.max(1, Math.floor(n/7));\n  buckets.forEach((b,i) => {\n    const v = values[i];\n    const barH = yMax ? (v/yMax)*plotH : 0;\n    const x = padLeft + i*barSlot + (barSlot-barW)/2;\n    const y = padTop + plotH - barH;\n    svg += `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(barH,0).toFixed(1)}" rx="4" style="fill:var(${colorVar})" class="bar" data-tip-name="${seriesName}" data-tip-group="${b.label}" data-tip-value="${valueFmt(v)}" data-tip-color="${colorVar}"></rect>`;\n    if (i % labelEvery === 0 || i === n-1) svg += `<text x="${(x+barW/2).toFixed(1)}" y="${height-10}" class="axis-label" text-anchor="middle">${b.label}</text>`;\n  });\n  svg += `<line x1="${padLeft}" y1="${padTop+plotH}" x2="${width-padRight}" y2="${padTop+plotH}" class="baseline"/>`;\n  svg += "</svg>";\n  return svg;\n}\n\nfunction stackedAreaChart(buckets, seriesNames, seriesValues, height){\n  height = height || 260;\n  const width = 760, padLeft=44, padRight=64, padTop=20, padBottom=34;\n  const plotW = width-padLeft-padRight, plotH = height-padTop-padBottom;\n  const n = buckets.length;\n  const totals = buckets.map((_,i) => seriesNames.reduce((acc,s) => acc + seriesValues[s][i], 0));\n  const yMax = niceMax(Math.max(...totals, 0));\n  const stepX = plotW / Math.max(1, n-1);\n  const xAt = i => padLeft + i*stepX;\n  let svg = `<svg viewBox="0 0 ${width} ${height}" class="chart-svg" role="img">`;\n  [0,0.5,1.0].forEach(frac => {\n    const y = padTop + plotH*(1-frac);\n    const val = Math.round(yMax*frac);\n    svg += `<line x1="${padLeft}" y1="${y.toFixed(1)}" x2="${width-padRight}" y2="${y.toFixed(1)}" class="gridline"/>`;\n    svg += `<text x="${padLeft-8}" y="${(y+4).toFixed(1)}" class="axis-label" text-anchor="end">${fmtInt(val)}</text>`;\n  });\n  const labelEvery = Math.max(1, Math.floor(n/6));\n  buckets.forEach((b,i) => { if (i % labelEvery === 0 || i === n-1) svg += `<text x="${xAt(i).toFixed(1)}" y="${height-10}" class="axis-label" text-anchor="middle">${b.label}</text>`; });\n\n  let cumBelow = new Array(n).fill(0);\n  seriesNames.forEach(sname => {\n    const vals = seriesValues[sname];\n    const topPts = vals.map((v,i) => [xAt(i), padTop + plotH - (yMax ? ((cumBelow[i]+v)/yMax)*plotH : 0)]);\n    const botPts = vals.map((v,i) => [xAt(i), padTop + plotH - (yMax ? (cumBelow[i]/yMax)*plotH : 0)]);\n    const path = "M " + topPts.map(p=>`${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join(" L ") + " L " + botPts.slice().reverse().map(p=>`${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join(" L ") + " Z";\n    const colorVar = PLAN_COLOR_VAR[sname] || "--text-muted";\n    svg += `<path d="${path}" style="fill:var(${colorVar})" class="area area-segment" fill-opacity="0.55" stroke="none"></path>`;\n    const lineTop = "M " + topPts.map(p=>`${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join(" L ");\n    svg += `<path d="${lineTop}" class="line" style="stroke:var(${colorVar})" fill="none"/>`;\n    cumBelow = vals.map((v,i) => cumBelow[i]+v);\n  });\n  svg += `<line x1="${padLeft}" y1="${padTop+plotH}" x2="${width-padRight}" y2="${padTop+plotH}" class="baseline"/>`;\n  svg += `<line class="crosshair-line" x1="${padLeft}" y1="${padTop}" x2="${padLeft}" y2="${padTop+plotH}" style="display:none"/>`;\n  svg += `<rect class="hover-capture" x="${padLeft}" y="${padTop}" width="${plotW}" height="${plotH}"/>`;\n  svg += "</svg>";\n  return {svg, meta: {padLeft, stepX, padTop, plotH, yMax, n, buckets, seriesNames, seriesValues}};\n}\n\n// ---------- render ----------\n\nfunction el(id){ return document.getElementById(id); }\n\nfunction renderDelta(elId, current, previous, invertGood){\n  const node = el(elId);\n  if (!previous){ node.textContent = ""; node.className = "stat-delta"; return; }\n  const pct = ((current - previous) / previous) * 100;\n  if (Math.abs(pct) < 0.05){ node.textContent = "invariato"; node.className = "stat-delta stat-delta-flat"; return; }\n  const up = pct > 0;\n  const good = invertGood ? !up : up;\n  node.textContent = (up ? "▲ " : "▼ ") + Math.abs(pct).toFixed(1) + "%";\n  node.className = "stat-delta " + (good ? "stat-delta-good" : "stat-delta-bad");\n}\n\nfunction planSubtext(byPlan, fmt){\n  return PLAN_ORDER.map(p => `${PLAN_SHORT_NAME[p]} ${fmt(byPlan[p])}`).join(" · ");\n}\n\nfunction render(){\n  const range = getSelectedRange();\n  const plan = state.plan;\n  const subs = filterByPlan(SUBS, plan);\n  const invs = filterByPlan(INVS, plan);\n\n  const snapToday = asOf(Math.floor(Date.now()/1000), subs);\n  const sospesiTotal = plan === "all" ? Object.values(SOSPESI).reduce((a,b)=>a+b,0) : (SOSPESI[plan]||0);\n\n  el("stat-mrr").textContent = fmtEur(snapToday.mrr);\n  el("stat-mrr-sub").textContent = planSubtext(snapToday.byPlanMrr, fmtEur);\n  el("stat-attivi").textContent = fmtInt(snapToday.attivi);\n  el("stat-attivi-sub").textContent = planSubtext(snapToday.byPlanAttivi, fmtInt);\n  el("stat-trial").textContent = fmtInt(snapToday.trial);\n  el("stat-trial-sub").textContent = planSubtext(snapToday.byPlanTrial, fmtInt);\n  el("stat-sospesi").textContent = fmtInt(sospesiTotal);\n\n  const s = computeSeries(range.startTs, range.endTs, subs, invs);\n  const incassiPeriodo = s.rinnoviAmt.reduce((a,b)=>a+b,0);\n  const nuoviTrialPeriodo = s.nuoviTrial.reduce((a,b)=>a+b,0);\n  const nuoviPagantiPeriodo = s.nuoviPaganti.reduce((a,b)=>a+b,0);\n  const cancellatiPeriodo = s.abbandoni.reduce((a,b)=>a+b,0);\n  const trialConvPeriodo = s.trialConvertiti.reduce((a,b)=>a+b,0);\n\n  el("period-label-1").textContent = range.label;\n  el("period-label-2").textContent = range.label;\n  el("stat-incassi-periodo").textContent = fmtEur(incassiPeriodo);\n  el("stat-nuovi-trial-periodo").textContent = fmtInt(nuoviTrialPeriodo);\n  el("stat-nuovi-paganti-periodo").textContent = fmtInt(nuoviPagantiPeriodo);\n  el("stat-cancellati-periodo").textContent = fmtInt(cancellatiPeriodo);\n  el("stat-trial-conv-periodo").textContent = fmtInt(trialConvPeriodo);\n\n  // variazione vs periodo precedente di uguale durata\n  const prevStart = range.startTs - (range.endTs - range.startTs);\n  const prevEnd = range.startTs;\n  const sPrev = computeSeries(prevStart, prevEnd, subs, invs);\n  renderDelta("delta-incassi-periodo", incassiPeriodo, sPrev.rinnoviAmt.reduce((a,b)=>a+b,0), false);\n  renderDelta("delta-nuovi-trial-periodo", nuoviTrialPeriodo, sPrev.nuoviTrial.reduce((a,b)=>a+b,0), false);\n  renderDelta("delta-nuovi-paganti-periodo", nuoviPagantiPeriodo, sPrev.nuoviPaganti.reduce((a,b)=>a+b,0), false);\n  renderDelta("delta-trial-conv-periodo", trialConvPeriodo, sPrev.trialConvertiti.reduce((a,b)=>a+b,0), false);\n  renderDelta("delta-cancellati-periodo", cancellatiPeriodo, sPrev.abbandoni.reduce((a,b)=>a+b,0), true);\n\n  const mrrChart = lineChart(s.buckets, [{name:"MRR", values:s.mrrSnap, colorVar:"--series-total", area:true}], 240, fmtEur);\n  el("chart-mrr-nel-tempo").innerHTML = mrrChart.svg; chartMeta["chart-mrr-nel-tempo"] = mrrChart.meta;\n  const churnChart = lineChart(s.churnBuckets, [{name:"Churn rate", values:s.churnRatePct, colorVar:"--series-abbandoni", area:true}], 220, fmtPct);\n  el("chart-churn-rate").innerHTML = churnChart.svg; chartMeta["chart-churn-rate"] = churnChart.meta;\n  const attiviChart = lineChart(s.buckets, [{name:"Attivi", values:s.attiviSnap, colorVar:"--series-total", area:true}], 240, fmtInt);\n  el("chart-attivi-nel-tempo").innerHTML = attiviChart.svg; chartMeta["chart-attivi-nel-tempo"] = attiviChart.meta;\n  const trendChart = lineChart(s.buckets, [{name:"Nuovi", values:s.nuovi, colorVar:"--series-starter"}, {name:"Abbandoni", values:s.abbandoni, colorVar:"--series-abbandoni"}], 260, fmtInt);\n  el("chart-trend").innerHTML = trendChart.svg; chartMeta["chart-trend"] = trendChart.meta;\n  el("chart-renewals").innerHTML = singleBarChart(s.buckets, s.rinnoviCount, "--series-starter", "Rinnovi", 240, fmtInt);\n  el("chart-failed").innerHTML = singleBarChart(s.buckets, s.falliti, "--status-critical", "Pagamenti falliti", 240, fmtInt);\n\n  const failReasons = computeFailureReasons(range.startTs, range.endTs, invs);\n  const frBody = el("failure-reasons-body");\n  const sortedReasons = Object.entries(failReasons.counts).sort((a,b) => b[1]-a[1]);\n  frBody.innerHTML = sortedReasons.length ? sortedReasons.map(([reason, count]) => {\n    const pct = failReasons.total ? (count/failReasons.total*100).toFixed(1) : "0.0";\n    const label = FAILURE_REASON_LABELS[reason] || reason;\n    return `<tr><td>${label}</td><td class="num">${count}</td><td class="num">${pct}%</td></tr>`;\n  }).join("") : `<tr><td colspan="3">Nessun pagamento fallito nel periodo</td></tr>`;\n\n  const churnReasons = computeChurnReasons(range.startTs, range.endTs, CHURN_REASONS_ENTRIES);\n  const crBody = el("churn-reasons-body");\n  const sortedChurnReasons = Object.entries(churnReasons.counts).sort((a,b) => b[1]-a[1]);\n  crBody.innerHTML = sortedChurnReasons.length ? sortedChurnReasons.map(([reason, count]) => {\n    const pct = churnReasons.total ? (count/churnReasons.total*100).toFixed(1) : "0.0";\n    return `<tr><td>${reason}</td><td class="num">${count}</td><td class="num">${pct}%</td></tr>`;\n  }).join("") : `<tr><td colspan="3">Nessun caso classificato nel periodo</td></tr>`;\n\n  // Totale fisso: sempre tutti i piani, sempre a oggi - non risente dei filtri data/piano in cima alla pagina\n  const snapTotalToday = asOf(Math.floor(Date.now()/1000), SUBS);\n  const accountSeries = {};\n  PLAN_ORDER.forEach(p => {\n    accountSeries[p] = [snapTotalToday.byPlanAttivi[p], snapTotalToday.byPlanTrial[p], SOSPESI[p]||0, snapTotalToday.byPlanCanc[p]];\n  });\n  el("chart-account").innerHTML = groupedBarChart(["Attivi","Trial","Sospesi","Cancellati"], PLAN_ORDER, accountSeries);\n\n  const byPlanAttiviSeries = {}, byPlanMrrSeries = {};\n  PLAN_ORDER.forEach(p => { byPlanAttiviSeries[p] = []; byPlanMrrSeries[p] = []; });\n  s.buckets.forEach(b => {\n    const snap = asOf(b.end-1, subs);\n    PLAN_ORDER.forEach(p => { byPlanAttiviSeries[p].push(snap.byPlanAttivi[p]); byPlanMrrSeries[p].push(snap.byPlanMrr[p]); });\n  });\n  const attiviPerPianoChart = stackedAreaChart(s.buckets, PLAN_ORDER, byPlanAttiviSeries, 260);\n  el("chart-attivi-per-piano-nel-tempo").innerHTML = attiviPerPianoChart.svg; chartMeta["chart-attivi-per-piano-nel-tempo"] = attiviPerPianoChart.meta;\n  const mrrPerPianoChart = stackedAreaChart(s.buckets, PLAN_ORDER, byPlanMrrSeries, 260);\n  el("chart-mrr-per-piano-nel-tempo").innerHTML = mrrPerPianoChart.svg; chartMeta["chart-mrr-per-piano-nel-tempo"] = mrrPerPianoChart.meta;\n}\n\nfunction setPreset(preset){\n  state.preset = preset;\n  document.querySelectorAll(".filter-preset-row").forEach(r => r.classList.toggle("selected", r.dataset.preset === preset));\n  el("date-filter-label").textContent = getSelectedRange().label;\n  el("date-filter-dropdown").hidden = true;\n  render();\n}\n\ndocument.addEventListener("DOMContentLoaded", () => {\n  ["chart-mrr-nel-tempo", "chart-churn-rate", "chart-attivi-nel-tempo", "chart-trend"].forEach(setupLineHover);\n  ["chart-renewals", "chart-failed", "chart-account"].forEach(setupBarHover);\n  ["chart-attivi-per-piano-nel-tempo", "chart-mrr-per-piano-nel-tempo"].forEach(setupAreaHover);\n\n  document.querySelectorAll(".filter-preset-row").forEach(row => {\n    row.addEventListener("click", () => setPreset(row.dataset.preset));\n  });\n  el("date-filter-btn").addEventListener("click", (e) => {\n    e.stopPropagation();\n    el("date-filter-dropdown").hidden = !el("date-filter-dropdown").hidden;\n  });\n  document.addEventListener("click", (e) => {\n    const dd = el("date-filter-dropdown");\n    if (!dd.hidden && !dd.contains(e.target) && e.target !== el("date-filter-btn")) dd.hidden = true;\n  });\n  el("custom-apply").addEventListener("click", () => {\n    const startVal = el("custom-start").value, endVal = el("custom-end").value;\n    const errorEl = el("custom-range-error");\n    if (!startVal || !endVal) return;\n    const startTs = Math.floor(new Date(startVal + "T00:00:00Z").getTime()/1000);\n    const endTs = Math.floor(new Date(endVal + "T00:00:00Z").getTime()/1000);\n    if (startTs >= endTs){ errorEl.hidden = false; return; }\n    errorEl.hidden = true;\n    state.customStart = startTs;\n    state.customEnd = endTs;\n    state.preset = "custom";\n    document.querySelectorAll(".filter-preset-row").forEach(r => r.classList.remove("selected"));\n    el("date-filter-label").textContent = getSelectedRange().label;\n    el("date-filter-dropdown").hidden = true;\n    render();\n  });\n  el("plan-filter").addEventListener("change", (e) => { state.plan = e.target.value; render(); });\n  setPreset("12m");\n});\n'

def build_html(data, churn_reasons=None):
    generated_at_iso = data["generated_at"]
    sospesi = data["sospesi"]
    for p in PLAN_ORDER:
        sospesi.setdefault(p, 0)

    churn_reasons = churn_reasons or {"entries": [], "source_note": ""}
    churn_reasons_note = churn_reasons.get("source_note", "")

    html = f"""<div class="viz-root">
<style>{CSS}</style>
<div id="viz-tooltip" class="viz-tooltip" hidden></div>

<h1>Dashboard SaaS — Freedom Builder AI</h1>
<p class="subtitle">Dati Stripe · istantanea generata il <span id="generated-at-label">—</span> · filtra data e piano qui sotto</p>

<div class="filter-bar">
  <div class="filter-control">
    <button class="filter-button" id="date-filter-btn" type="button">
      <span id="date-filter-label">Ultimi 12 mesi</span><span class="chevron">▾</span>
    </button>
    <div class="filter-dropdown" id="date-filter-dropdown" hidden>
      <div class="filter-preset-row" data-preset="today"><span class="check">✓</span>Oggi</div>
      <div class="filter-preset-row" data-preset="7d"><span class="check">✓</span>Ultimi 7 giorni</div>
      <div class="filter-preset-row" data-preset="30d"><span class="check">✓</span>Ultimi 30 giorni</div>
      <div class="filter-preset-row" data-preset="90d"><span class="check">✓</span>Ultimi 90 giorni</div>
      <div class="filter-preset-row" data-preset="month"><span class="check">✓</span>Mese corrente</div>
      <div class="filter-preset-row selected" data-preset="12m"><span class="check">✓</span>Ultimi 12 mesi</div>
      <div class="filter-preset-row" data-preset="all"><span class="check">✓</span>Da sempre</div>
      <div class="filter-custom-range">
        <div class="filter-custom-label">Intervallo personalizzato</div>
        <input type="date" id="custom-start"> <span style="color:var(--text-muted)">–</span> <input type="date" id="custom-end">
        <button id="custom-apply" type="button">Applica</button>
        <div class="filter-error" id="custom-range-error" hidden>La data di inizio deve precedere quella di fine.</div>
      </div>
    </div>
  </div>
  <div class="filter-control">
    <select id="plan-filter" class="filter-select">
      {PLAN_OPTIONS_HTML}
    </select>
  </div>
</div>

<p class="section-label">Dati di oggi</p>
<div class="stat-section">
  <div class="stat-help">
    <p class="stat-help-title">Come leggere questi numeri</p>
    <ul>
      <li><b>MRR totale</b> — fatturato ricorrente mensile di tutti gli account oggi attivi.</li>
      <li><b>Account attivi</b> — abbonamenti che pagano regolarmente oggi (non in trial, non cancellati).</li>
      <li><b>Account in trial</b> — in periodo di prova gratuita, non ancora fatturati.</li>
      <li><b>Account sospesi</b> — pagamento fallito, Stripe sta ritentando l'addebito automaticamente.</li>
    </ul>
  </div>
  <div class="stat-grid">
    <div class="stat-tile">
      <div class="stat-label">MRR totale</div>
      <div class="stat-value" id="stat-mrr">—</div>
      <div class="stat-sub" id="stat-mrr-sub"></div>
    </div>
    <div class="stat-tile">
      <div class="stat-label">Account attivi</div>
      <div class="stat-value" id="stat-attivi">—</div>
      <div class="stat-sub" id="stat-attivi-sub"></div>
    </div>
    <div class="stat-tile">
      <div class="stat-label">Account in trial</div>
      <div class="stat-value" id="stat-trial">—</div>
      <div class="stat-sub" id="stat-trial-sub"></div>
    </div>
    <div class="stat-tile">
      <div class="stat-label">Account sospesi</div>
      <div class="stat-value" id="stat-sospesi">—</div>
      <div class="stat-sub">Pagamento fallito, in retry — sempre a oggi (Stripe non conserva lo storico di questo stato)</div>
    </div>
  </div>
</div>

<p class="section-label">Nel periodo selezionato (<span id="period-label-1">—</span>) · variazione vs periodo precedente di uguale durata</p>
<div class="stat-section">
  <div class="stat-help">
    <p class="stat-help-title">Come leggere questi numeri</p>
    <ul>
      <li><b>Incassi nel periodo</b> — totale dei rinnovi pagati con successo nell'intervallo scelto.</li>
      <li><b>Nuovi trial</b> — nuovi abbonamenti iniziati con periodo di prova nell'intervallo.</li>
      <li><b>Nuovi paganti diretti</b> — nuovi abbonamenti partiti subito a pagamento, senza trial.</li>
      <li><b>Trial convertiti</b> — trial arrivati a scadenza e diventati account paganti (non cancellati).</li>
      <li><b>Cancellati</b> — abbonamenti cancellati nell'intervallo scelto.</li>
      <li>▲/▼ confronta con il periodo immediatamente precedente, di uguale durata.</li>
    </ul>
  </div>
  <div class="stat-grid">
    <div class="stat-tile">
      <div class="stat-label">Incassi nel periodo</div>
      <div class="stat-value" id="stat-incassi-periodo">—</div>
      <div class="stat-sub">Rinnovi pagati con successo</div>
      <div class="stat-delta" id="delta-incassi-periodo"></div>
    </div>
    <div class="stat-tile">
      <div class="stat-label">Nuovi trial</div>
      <div class="stat-value" id="stat-nuovi-trial-periodo">—</div>
      <div class="stat-delta" id="delta-nuovi-trial-periodo"></div>
    </div>
    <div class="stat-tile">
      <div class="stat-label">Nuovi paganti diretti</div>
      <div class="stat-value" id="stat-nuovi-paganti-periodo">—</div>
      <div class="stat-sub">Senza periodo di prova</div>
      <div class="stat-delta" id="delta-nuovi-paganti-periodo"></div>
    </div>
    <div class="stat-tile">
      <div class="stat-label">Trial convertiti in attivi</div>
      <div class="stat-value" id="stat-trial-conv-periodo">—</div>
      <div class="stat-delta" id="delta-trial-conv-periodo"></div>
    </div>
    <div class="stat-tile">
      <div class="stat-label">Cancellati</div>
      <div class="stat-value" id="stat-cancellati-periodo">—</div>
      <div class="stat-delta" id="delta-cancellati-periodo"></div>
    </div>
  </div>
</div>

<div class="panel">
  <h2>MRR nel tempo</h2>
  <p class="panel-note">Ricostruito alla fine di ogni intervallo — <span id="period-label-2">—</span></p>
  <div id="chart-mrr-nel-tempo"></div>
</div>

<div class="panel">
  <h2>Churn rate mensile</h2>
  <p class="panel-note">Abbandoni del mese / attivi a inizio mese — granularità sempre mensile, indipendente dal periodo selezionato</p>
  <div id="chart-churn-rate"></div>
</div>

<div class="panel">
  <h2>Account attivi nel tempo</h2>
  <div id="chart-attivi-nel-tempo"></div>
</div>

<div class="panel">
  <h2>Nuove sottoscrizioni vs abbandoni</h2>
  <p class="panel-note">Conteggio per bucket di data di creazione / cancellazione abbonamento</p>
  <div id="chart-trend"></div>
</div>

<div class="panel">
  <h2>Rinnovi</h2>
  <p class="panel-note">Numero di fatture di rinnovo pagate con successo</p>
  <div id="chart-renewals"></div>
</div>

<div class="panel">
  <h2><span class="warn-icon">⚠</span> Pagamenti falliti</h2>
  <p class="panel-note">Fatture con almeno un tentativo di addebito fallito (in retry o non riscuotibili)</p>
  <div id="chart-failed"></div>
</div>

<div class="panel">
  <h2>Cause dei pagamenti falliti</h2>
  <p class="panel-note">Nel periodo selezionato — motivo del rifiuto rilevato da Stripe sull'ultimo tentativo di addebito</p>
  <table>
    <tr><th>Motivo</th><th class="num">Conteggio</th><th class="num">%</th></tr>
    <tbody id="failure-reasons-body"></tbody>
  </table>
</div>

<div class="panel">
  <h2>Motivazioni di abbandono</h2>
  <p class="panel-note">{churn_reasons_note} — nel periodo selezionato sopra, solo conteggi aggregati (nessun dato cliente)</p>
  <table>
    <tr><th>Motivo</th><th class="num">Conteggio</th><th class="num">%</th></tr>
    <tbody id="churn-reasons-body"></tbody>
  </table>
</div>

<div class="panel">
  <h2>Account attivi per piano nel tempo</h2>
  <div class="legend">
{PLAN_LEGEND_HTML}
  </div>
  <div id="chart-attivi-per-piano-nel-tempo"></div>
</div>

<div class="panel">
  <h2>MRR per piano nel tempo</h2>
  <div class="legend">
{PLAN_LEGEND_HTML}
  </div>
  <div id="chart-mrr-per-piano-nel-tempo"></div>
</div>

<p class="section-label">⏸ Altri dati statici — non cambiano con i filtri qui sopra</p>

<div class="panel">
  <h2>Account per stato e piano — totale attuale</h2>
  <p class="panel-note">Tabella riassuntiva: quanti account ci sono OGGI in ciascuno stato (Attivi, Trial, Sospesi, Cancellati) per ciascun piano. È un totale fisso, non collegato ai filtri data/piano in cima alla pagina — non cambia se selezioni un periodo diverso.</p>
  <div class="legend">
{PLAN_LEGEND_HTML}
  </div>
  <div id="chart-account"></div>
</div>

<p class="footer-note">
  Come funziona: la pagina contiene lo storico grezzo di ogni abbonamento (data creazione, fine trial, cancellazione) e fattura, e ricalcola tutto nel browser in base ai filtri — nessuna chiamata a un server. MRR/Attivi/Trial/Cancellati per una data passata sono ricostruiti dalle date effettive di Stripe (approssimazione: ignora eventuali periodi di sospensione passati, che Stripe non conserva). "Sospesi" mostra sempre lo stato attuale.
</p>
</div>
<script>
const GENERATED_AT = {json.dumps(generated_at_iso)};
const SUBS = {json.dumps(data['subs'], separators=(',',':'))};
const INVS = {json.dumps(data['invs'], separators=(',',':'))};
const SOSPESI = {json.dumps(sospesi, separators=(',',':'))};
const CHURN_REASONS_ENTRIES = {json.dumps(churn_reasons.get('entries', []), separators=(',',':'))};
{JS_ENGINE}
</script>"""
    return html



if __name__ == "__main__":
    here = os.path.dirname(__file__) or "."
    data = fetch_records()
    churn_reasons = None
    churn_reasons_path = os.path.join(here, "data", "churn_reasons.json")
    if os.path.exists(churn_reasons_path):
        with open(churn_reasons_path) as f:
            churn_reasons = json.load(f)
    html = build_html(data, churn_reasons)
    out_dir = os.path.join(here, "public")
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, "index.html")
    with open(out_path, "w") as f:
        f.write(html)
    print(f"OK: scritto {out_path} ({len(html)} bytes)")
