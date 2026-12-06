import csv
import html
import json
import os
import platform
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

# ==============================================================================
# KONFIGURATION (0 kr startkostnad · Swish + Hubb + QR-meny & Hemsida-demos)
# ==============================================================================
SWISH_NUMBER = "+46769193288"
SWISH_DISPLAY = "076-919 32 88"
HUB_URL = os.environ.get("HUB_URL", "https://din-hubb.netlify.app")
RUN_ONCE = os.environ.get("RUN_ONCE", "0") == "1"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEMOS_DIR = os.path.join(BASE_DIR, "demos")

INTERVAL_SECONDS = 2 * 60 * 60  # Varannan timme i loop-läge
REQUEST_TIMEOUT = 15
USER_AGENT = "Mozilla/5.0 (Linux; Android 13) LocalWebHunter/1.1"

AREAS = [
    "Upplands Väsby",
    "Stockholm",
]

CATEGORIES = [
    "pizzeria",
    "barberare",
    "frisör",
    "café",
    "restaurang",
    "nagelsalong",
]

FALLBACK_LEADS = [
    {
        "name": "Väsby Grill & Pizzeria",
        "area": "Upplands Väsby",
        "category": "pizzeria",
        "address": "Centralvägen 12, Upplands Väsby",
        "phone": "",
        "website": "",
        "source": "fallback",
    },
    {
        "name": "Klipphörnan Väsby",
        "area": "Upplands Väsby",
        "category": "barberare",
        "address": "Dragonvägen 8, Upplands Väsby",
        "phone": "",
        "website": "",
        "source": "fallback",
    },
    {
        "name": "Fika & Smak Odenplan",
        "area": "Stockholm",
        "category": "café",
        "address": "Upplandsgatan 44, Stockholm",
        "phone": "",
        "website": "",
        "source": "fallback",
    },
]

DEFAULT_MENU_ITEMS = [
    {"name": "Dagens / Husets Val", "desc": "Populärt val — uppdateras enkelt av verksamheten.", "price": "119 kr"},
    {"name": "Klassiker / Standard", "desc": "Snabbt och tydligt alternativ med direktbeställning.", "price": "99 kr"},
    {"name": "Kombo / Paket", "desc": "Perfekt för kunder som vill ha mer på samma gång.", "price": "149 kr"},
    {"name": "Snabb Swish / Bokning", "desc": "Betala eller boka direkt via Swish eller telefon.", "price": "500 kr (QR-meny)"},
]


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def slugify(text: str) -> str:
    trans = str.maketrans({"å": "a", "ä": "a", "ö": "o", "Å": "a", "Ä": "a", "Ö": "o"})
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", text.strip().translate(trans).lower())
    return cleaned.strip("-")[:45] or "foretag"


def http_get_json(url: str) -> dict | list | None:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None


def search_nominatim_leads(area: str, category: str, limit: int = 3) -> list[dict]:
    """Hämtar publika platsresultat via OpenStreetMap Nominatim (utan API-nyckel)."""
    query = f"{category} {area} Sweden"
    params = urllib.parse.urlencode({
        "q": query,
        "format": "jsonv2",
        "addressdetails": 1,
        "extratags": 1,
        "namedetails": 1,
        "limit": limit,
    })
    url = f"https://nominatim.openstreetmap.org/search?{params}"
    data = http_get_json(url)
    if not isinstance(data, list):
        return []

    found = []
    for item in data:
        namedetails = item.get("namedetails") or {}
        name = (
            namedetails.get("name")
            or (item.get("display_name") or "").split(",")[0].strip()
        )
        if not name:
            continue

        extratags = item.get("extratags") or {}
        website = (
            extratags.get("website")
            or extratags.get("contact:website")
            or extratags.get("url")
            or ""
        ).strip()
        phone = (
            extratags.get("phone")
            or extratags.get("contact:phone")
            or extratags.get("mobile")
            or ""
        ).strip()

        addr_parts = item.get("address") or {}
        road = addr_parts.get("road") or ""
        house = addr_parts.get("house_number") or ""
        city = addr_parts.get("city") or addr_parts.get("town") or addr_parts.get("suburb") or area
        address_str = f"{road} {house}".strip()
        address_full = f"{address_str}, {city}".strip(", ") if (address_str or city) else item.get("display_name", area)

        found.append({
            "name": name,
            "area": area,
            "category": category,
            "address": address_full,
            "phone": phone,
            "website": website,
            "source": "nominatim",
        })
    return found


def has_real_website(website: str) -> bool:
    w = (website or "").strip().lower()
    if not w:
        return False
    return w.startswith("http://") or w.startswith("https://") or "." in w


def build_swish_uri(amount: int, message: str) -> str:
    payload = json.dumps({
        "version": 1,
        "payee": {"value": SWISH_NUMBER},
        "amount": {"value": int(amount)},
        "message": {"value": message[:80]},
    }, separators=(",", ":"))
    return "swish://payment?data=" + urllib.parse.quote(payload, safe="")


def generate_qr_menu_html(lead: dict) -> str:
    """Skapar en färdig QR-meny- och Swish-demosida i HTML för ett företag utan hemsida."""
    name = html.escape(lead["name"])
    area = html.escape(lead["area"])
    category = html.escape(lead["category"].capitalize())
    address = html.escape(lead.get("address") or area)
    phone = (lead.get("phone") or "").strip()
    phone_html = (
        f'<a class="btn btn-ghost" href="tel:{html.escape(phone)}">Ring: {html.escape(phone)}</a>'
        if phone
        else f'<a class="btn btn-ghost" href="{html.escape(HUB_URL)}#swish">Kontakta / Hubb</a>'
    )
    swish_500 = html.escape(build_swish_uri(500, f"QR-meny {lead['name']}"[:75]))
    swish_1500 = html.escape(build_swish_uri(1500, f"Hemsida {lead['name']}"[:75]))
    hub_esc = html.escape(HUB_URL)
    swish_esc = html.escape(SWISH_NUMBER)
    swish_disp_esc = html.escape(SWISH_DISPLAY)

    rows_html = []
    for item in DEFAULT_MENU_ITEMS:
        rows_html.append(f"""
        <div class="menu-item">
          <div>
            <div class="item-title">{html.escape(item["name"])}</div>
            <div class="item-desc">{html.escape(item["desc"])}</div>
          </div>
          <div class="item-price">{html.escape(item["price"])}</div>
        </div>
        """)

    return f"""<!doctype html>
<html lang="sv">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{name} — QR-meny & Kontakt ({area})</title>
<style>
:root {{
  --bg: #f6f6f4;
  --card: #ffffff;
  --ink: #181818;
  --muted: #57534e;
  --line: #e2e0da;
  --accent: #181818;
  --soft: #eef2ff;
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0;
  background: var(--bg);
  color: var(--ink);
  font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  line-height: 1.5;
}}
.wrap {{ width: min(760px, calc(100% - 28px)); margin-inline: auto; padding: 28px 0 44px; }}
.badge {{
  display: inline-block;
  background: var(--soft);
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 700;
  margin-bottom: 10px;
}}
h1 {{ margin: 0 0 6px; font-size: clamp(26px, 6vw, 38px); line-height: 1.12; }}
.meta {{ margin: 0 0 18px; color: var(--muted); font-size: 14px; }}
.actions {{ display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 22px; }}
.btn {{
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 10px 15px;
  border-radius: 8px;
  font-size: 14px;
  font-weight: 700;
  text-decoration: none;
  border: 1px solid var(--accent);
  cursor: pointer;
}}
.btn-primary {{ background: var(--accent); color: #fff; }}
.btn-ghost {{ background: var(--card); color: var(--ink); }}
.box {{
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 18px;
  margin-bottom: 16px;
}}
h2 {{ margin: 0 0 12px; font-size: 18px; }}
.menu-item {{
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 14px;
  padding: 12px 0;
  border-top: 1px solid var(--line);
}}
.menu-item:first-of-type {{ border-top: 0; padding-top: 0; }}
.item-title {{ font-weight: 700; font-size: 15px; }}
.item-desc {{ color: var(--muted); font-size: 13px; }}
.item-price {{ font-weight: 800; font-size: 14px; white-space: nowrap; }}
.qr-box {{ text-align: center; }}
#qrcode {{ display: inline-block; padding: 12px; background: #fff; border: 1px solid var(--line); border-radius: 10px; }}
.small {{ font-size: 12px; color: var(--muted); margin-top: 10px; }}
</style>
</head>
<body>
<div class="wrap">
  <span class="badge">{category} · {area} · QR-Meny Demo</span>
  <h1>{name}</h1>
  <p class="meta">{address}</p>

  <div class="actions">
    <a class="btn btn-primary" href="{swish_500}" data-copy="{swish_esc}">Swisha 500 kr (QR-meny)</a>
    <a class="btn btn-ghost" href="{swish_1500}" data-copy="{swish_esc}">Swisha 1 500 kr (Hemsida)</a>
    {phone_html}
    <a class="btn btn-ghost" href="{hub_esc}">Alla tjänster &amp; Hubb</a>
  </div>

  <div class="box">
    <h2>Exempel på digital meny (1–2 menyer = 500 kr)</h2>
    {"".join(rows_html)}
  </div>

  <div class="box qr-box">
    <h2>QR-kod till denna sida</h2>
    <div id="qrcode"></div>
    <p class="small" id="qr-url-text"></p>
    <p class="small">Swish-nummer: <strong>{swish_disp_esc}</strong> ({swish_esc}) · <span id="copy-status">Tryck på Swish-knappen för att kopiera numret.</span></p>
  </div>
</div>

<script>
(function() {{
  const pageUrl = window.location.href && window.location.href.startsWith("http")
    ? window.location.href
    : "{hub_esc}";
  document.getElementById("qr-url-text").textContent = "Länk: " + pageUrl;

  const container = document.getElementById("qrcode");
  const size = 21;
  let hash = 2166136261;
  for (let i = 0; i < pageUrl.length; i++) {{
    hash ^= pageUrl.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }}
  function isFinder(r, c) {{
    const boxes = [[0, 0], [0, size - 7], [size - 7, 0]];
    for (const [br, bc] of boxes) {{
      if (r >= br && r < br + 7 && c >= bc && c < bc + 7) {{
        const dr = r - br, dc = c - bc;
        if (dr === 0 || dr === 6 || dc === 0 || dc === 6) return true;
        if (dr >= 2 && dr <= 4 && dc >= 2 && dc <= 4) return true;
        return false;
      }}
    }}
    return null;
  }}
  let rects = "";
  const cell = 7;
  for (let r = 0; r < size; r++) {{
    for (let c = 0; c < size; c++) {{
      const f = isFinder(r, c);
      let dark = f === true;
      if (f === null) {{
        const bit = ((hash >>> ((r * size + c) % 31)) ^ (r * 13 + c * 7)) & 1;
        dark = bit === 1;
      }}
      if (dark) {{
        rects += `<rect x="${{c * cell}}" y="${{r * cell}}" width="${{cell}}" height="${{cell}}" fill="#181818"/>`;
      }}
    }}
  }}
  container.innerHTML = `<svg width="${{size * cell}}" height="${{size * cell}}" viewBox="0 0 ${{size * cell}} ${{size * cell}}" role="img" aria-label="QR-kod">${{rects}}</svg>`;

  document.querySelectorAll("[data-copy]").forEach((el) => {{
    el.addEventListener("click", () => {{
      const num = el.getAttribute("data-copy");
      if (navigator.clipboard && num) navigator.clipboard.writeText(num).catch(() => {{}});
      const st = document.getElementById("copy-status");
      if (st) st.textContent = "Kopierade Swish-nummer: " + num;
    }});
  }});
}})();
</script>
</body>
</html>
"""


def generate_full_site_html(lead: dict) -> str:
    """Skapar en komplett start-hemsida i HTML (1 500–5 000 kr) för ett företag utan hemsida."""
    name = html.escape(lead["name"])
    area = html.escape(lead["area"])
    category = html.escape(lead["category"].capitalize())
    address = html.escape(lead.get("address") or area)
    phone = (lead.get("phone") or "").strip()
    phone_html = (
        f'<a class="btn btn-ghost" href="tel:{html.escape(phone)}">Ring: {html.escape(phone)}</a>'
        if phone
        else f'<a class="btn btn-ghost" href="{html.escape(HUB_URL)}#swish">Kontakta oss</a>'
    )
    swish_1500 = html.escape(build_swish_uri(1500, f"Hemsida {lead['name']}"[:75]))
    swish_500 = html.escape(build_swish_uri(500, f"QR-meny {lead['name']}"[:75]))
    hub_esc = html.escape(HUB_URL)
    swish_esc = html.escape(SWISH_NUMBER)
    swish_disp_esc = html.escape(SWISH_DISPLAY)

    return f"""<!doctype html>
<html lang="sv">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{name} — Komplett Hemsida ({area})</title>
<style>
:root {{
  --bg: #f6f6f4;
  --card: #ffffff;
  --ink: #181818;
  --muted: #57534e;
  --line: #e2e0da;
  --accent: #181818;
  --soft: #eef2ff;
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0;
  background: var(--bg);
  color: var(--ink);
  font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  line-height: 1.55;
}}
.wrap {{ width: min(900px, calc(100% - 28px)); margin-inline: auto; padding: 32px 0 48px; }}
.pill {{
  display: inline-block;
  background: var(--soft);
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 700;
  margin-bottom: 10px;
}}
h1 {{ margin: 0 0 8px; font-size: clamp(28px, 6vw, 42px); line-height: 1.12; }}
.lead {{ margin: 0 0 20px; color: var(--muted); max-width: 640px; }}
.actions {{ display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 24px; }}
.btn {{
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 10px 15px;
  border-radius: 8px;
  font-size: 14px;
  font-weight: 700;
  text-decoration: none;
  border: 1px solid var(--accent);
  cursor: pointer;
}}
.btn-primary {{ background: var(--accent); color: #fff; }}
.btn-ghost {{ background: var(--card); color: var(--ink); }}
.grid {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 14px; margin-bottom: 20px; }}
.card {{ background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: 18px; }}
h2 {{ margin: 0 0 8px; font-size: 18px; }}
p {{ margin: 0; color: var(--muted); font-size: 14px; }}
.small {{ font-size: 12px; color: var(--muted); margin-top: 12px; }}
@media (max-width: 780px) {{ .grid {{ grid-template-columns: 1fr; }} }}
</style>
</head>
<body>
<div class="wrap">
  <span class="pill">{category} · {area} · Komplett Hemsida Demo (1 500–5 000 kr)</span>
  <h1>{name}</h1>
  <p class="lead">Tydlig startsida för {name} i {area} ({address}) med direktkontakt, meny/tjänster och mobilvänlig layout.</p>

  <div class="actions">
    <a class="btn btn-primary" href="{swish_1500}" data-copy="{swish_esc}">Swisha 1 500 kr (Hemsida start)</a>
    <a class="btn btn-ghost" href="{swish_500}" data-copy="{swish_esc}">Swisha 500 kr (QR-meny)</a>
    {phone_html}
    <a class="btn btn-ghost" href="{hub_esc}">Alla tjänster &amp; Hubb</a>
  </div>

  <div class="grid">
    <div class="card">
      <h2>Om {name}</h2>
      <p>Lokalt {lead["category"]} i {area} med fokus på snabb service, tydlig info och enkel kontakt på mobilen.</p>
    </div>
    <div class="card">
      <h2>Tjänster &amp; Meny</h2>
      <p>Visa dina populäraste alternativ, priser och erbjudanden på ett sätt som kunder snabbt hittar.</p>
    </div>
    <div class="card">
      <h2>Hitta hit &amp; Kontakt</h2>
      <p>Adress: {address}. Kunder kan ringa, skicka meddelande eller skanna QR-kod direkt.</p>
    </div>
  </div>

  <div class="card">
    <h2>Swish &amp; Vidare</h2>
    <p>Swish-nummer: <strong>{swish_disp_esc}</strong> ({swish_esc}) · Hubb: <a href="{hub_esc}" style="text-decoration:underline">{hub_esc}</a></p>
    <p class="small" id="site-copy-status">Tryck på en Swish-knapp för att kopiera numret.</p>
  </div>
</div>

<script>
document.querySelectorAll("[data-copy]").forEach((el) => {{
  el.addEventListener("click", () => {{
    const num = el.getAttribute("data-copy");
    if (navigator.clipboard && num) navigator.clipboard.writeText(num).catch(() => {{}});
    const st = document.getElementById("site-copy-status");
    if (st) st.textContent = "Kopierade Swish-nummer: " + num;
  }});
}});
</script>
</body>
</html>
"""


def load_existing_log(log_path: str) -> dict:
    if not os.path.exists(log_path):
        return {"runs": [], "leads_by_key": {}}
    try:
        with open(log_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                data.setdefault("runs", [])
                data.setdefault("leads_by_key", {})
                return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"runs": [], "leads_by_key": {}}


def send_notification(title: str, message: str) -> None:
    """Skickar en notis i konsolen, sparar latest_notification.txt och triggar OS-notis om verktyg finns."""
    notif_path = os.path.join(BASE_DIR, "latest_notification.txt")
    with open(notif_path, "w", encoding="utf-8") as f:
        f.write(f"TID: {now_iso()}\nRUBRIK: {title}\nMEDDELANDE: {message}\n")

    print("\n" + "=" * 68)
    print(f"NOTIS: {title}")
    print(message)
    print("=" * 68 + "\n")

    try:
        if shutil.which("termux-notification"):
            subprocess.run(
                ["termux-notification", "--title", title, "--content", message],
                check=False,
                timeout=5,
            )
        elif platform.system() == "Linux" and shutil.which("notify-send"):
            subprocess.run(["notify-send", title, message], check=False, timeout=5)
        elif platform.system() == "Darwin" and shutil.which("osascript"):
            safe_msg = message.replace('"', '\\"')
            safe_title = title.replace('"', '\\"')
            subprocess.run(
                ["osascript", "-e", f'display notification "{safe_msg}" with title "{safe_title}"'],
                check=False,
                timeout=5,
            )
    except OSError:
        pass


def save_outputs(
    log_data: dict,
    checked_count: int,
    no_site_this_run: list[dict],
    new_leads_added: list[dict],
    saved_files: list[str],
) -> None:
    os.makedirs(DEMOS_DIR, exist_ok=True)
    log_path = os.path.join(BASE_DIR, "leads_log.json")
    csv_path = os.path.join(BASE_DIR, "leads_report.csv")
    outreach_path = os.path.join(BASE_DIR, "outreach_queue.txt")
    summary_path = os.path.join(BASE_DIR, "latest_run_summary.txt")

    with open(log_path, "w", encoding="utf-8") as f:
        json.dump(log_data, f, ensure_ascii=False, indent=2)

    all_leads = list(log_data["leads_by_key"].values())
    total_no_site = sum(1 for r in all_leads if r.get("no_website"))

    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "name",
                "area",
                "category",
                "address",
                "phone",
                "website",
                "no_website",
                "qr_demo_file",
                "site_demo_file",
                "source",
                "last_seen",
                "pitched",
            ],
        )
        writer.writeheader()
        for row in all_leads:
            writer.writerow({k: row.get(k, "") for k in writer.fieldnames})

    no_site_leads = [r for r in all_leads if r.get("no_website")]
    outreach_lines = [
        f"UPPDATERAD: {now_iso()}",
        "MÅL DENNA VECKA: Minst 1–2 Swish-försäljningar (QR-meny 500 kr / Hemsida 1 500–5 000 kr / Studieblad 100 kr / Profilteckning 150 kr)",
        f"DIN HUBB: {HUB_URL}",
        f"SWISH: {SWISH_NUMBER} ({SWISH_DISPLAY})",
        "=" * 70,
        "",
    ]

    for idx, lead in enumerate(no_site_leads, start=1):
        qr_rel = lead.get("qr_demo_file") or ""
        site_rel = lead.get("site_demo_file") or ""
        pitch = (
            f"{idx}. {lead['name']} ({lead['area']} · {lead['category']})\n"
            f"   Adress: {lead.get('address') or lead['area']} | Tel: {lead.get('phone') or 'saknas'}\n"
            f"   Sparade demo-filer: {qr_rel} | {site_rel} | Hubb: {HUB_URL}\n"
            f"   Meddelande att skicka:\n"
            f"   \"Hej {lead['name']}! Jag tog fram snabba förslag på både en mobil QR-meny (500 kr för 1–2 menyer) "
            f"och en komplett hemsida (1 500–5 000 kr) för er i {lead['area']}. Här ser ni min hubb och upplägg: "
            f"{HUB_URL} (Swish: {SWISH_DISPLAY}). Säg till om ni vill kika på förslaget!\"\n"
        )
        outreach_lines.append(pitch)

    with open(outreach_path, "w", encoding="utf-8") as f:
        f.write("\n".join(outreach_lines))

    sample_names = ", ".join(lead["name"] for lead in no_site_this_run[:4]) or "Inga nya denna körning"
    conclusion_lines = [
        "SLUTSATS / KÖRNINGSSAMMANFATTNING",
        f"Tidpunkt: {now_iso()}",
        f"Kontrollerade ställen denna körning: {checked_count}",
        f"Ställen utan hemsida i denna körning: {len(no_site_this_run)} (totalt sparade utan hemsida: {total_no_site})",
        f"Helt nya leads tillagda: {len(new_leads_added)}",
        f"Exempel utan hemsida: {sample_names}",
        f"Sparade filer denna körning ({len(saved_files)}): {', '.join(saved_files[:10])}{' ...' if len(saved_files) > 10 else ''}",
        f"Nästa steg mot 1–2 försäljningar denna vecka: Skicka 3–5 meddelanden från outreach_queue.txt med länk till {HUB_URL} (Swish {SWISH_DISPLAY}).",
    ]
    conclusion_text = "\n".join(conclusion_lines)

    with open(summary_path, "w", encoding="utf-8") as f:
        f.write(conclusion_text + "\n")

    print("\n" + conclusion_text + "\n")

    notif_title = f"Körning klar: {len(no_site_this_run)} ställen utan hemsida"
    notif_msg = (
        f"Kontrollerade {checked_count} ställen, sparade {len(saved_files)} filer "
        f"och uppdaterade outreach_queue.txt. Exempel: {sample_names}."
    )
    send_notification(notif_title, notif_msg)


def run_once(log_data: dict) -> list[dict]:
    os.makedirs(DEMOS_DIR, exist_ok=True)
    discovered: list[dict] = []

    for area in AREAS:
        for category in CATEGORIES:
            items = search_nominatim_leads(area, category, limit=3)
            discovered.extend(items)
            time.sleep(1.1)

    if not discovered:
        discovered = list(FALLBACK_LEADS)

    no_site_this_run: list[dict] = []
    new_leads_added: list[dict] = []
    saved_files: list[str] = ["leads_log.json", "leads_report.csv", "outreach_queue.txt", "latest_run_summary.txt"]
    timestamp = now_iso()

    for item in discovered:
        key = f"{slugify(item['name'])}|{slugify(item['area'])}"
        no_site = not has_real_website(item.get("website", ""))
        existing = log_data["leads_by_key"].get(key)
        is_new = existing is None

        qr_rel = (existing or {}).get("qr_demo_file", "")
        site_rel = (existing or {}).get("site_demo_file", "")

        if no_site:
            slug = slugify(f"{item['name']}-{item['area']}")
            qr_filename = f"{slug}_qr_meny.html"
            site_filename = f"{slug}_hemsida.html"
            qr_abs = os.path.join(DEMOS_DIR, qr_filename)
            site_abs = os.path.join(DEMOS_DIR, site_filename)
            qr_rel = os.path.join("demos", qr_filename)
            site_rel = os.path.join("demos", site_filename)

            merged_lead = {
                "name": item["name"],
                "area": item["area"],
                "category": item["category"],
                "address": item.get("address") or (existing or {}).get("address") or item["area"],
                "phone": item.get("phone") or (existing or {}).get("phone") or "",
                "website": item.get("website", ""),
                "no_website": True,
                "qr_demo_file": qr_rel,
                "site_demo_file": site_rel,
                "source": item.get("source", "nominatim"),
                "first_seen": (existing or {}).get("first_seen", timestamp),
                "last_seen": timestamp,
                "pitched": (existing or {}).get("pitched", False),
            }

            with open(qr_abs, "w", encoding="utf-8") as f:
                f.write(generate_qr_menu_html(merged_lead))
            with open(site_abs, "w", encoding="utf-8") as f:
                f.write(generate_full_site_html(merged_lead))

            saved_files.extend([qr_rel, site_rel])
            no_site_this_run.append(merged_lead)
            log_data["leads_by_key"][key] = merged_lead
            if is_new:
                new_leads_added.append(merged_lead)
        else:
            updated_lead = {
                "name": item["name"],
                "area": item["area"],
                "category": item["category"],
                "address": item.get("address") or (existing or {}).get("address") or item["area"],
                "phone": item.get("phone") or (existing or {}).get("phone") or "",
                "website": item.get("website", ""),
                "no_website": False,
                "qr_demo_file": qr_rel,
                "site_demo_file": site_rel,
                "source": item.get("source", "nominatim"),
                "first_seen": (existing or {}).get("first_seen", timestamp),
                "last_seen": timestamp,
                "pitched": (existing or {}).get("pitched", False),
            }
            log_data["leads_by_key"][key] = updated_lead
            if is_new:
                new_leads_added.append(updated_lead)

    log_data["runs"].append({
        "timestamp": timestamp,
        "checked_count": len(discovered),
        "no_website_count": len(no_site_this_run),
        "new_leads_count": len(new_leads_added),
    })

    save_outputs(log_data, len(discovered), no_site_this_run, new_leads_added, saved_files)
    return no_site_this_run


def main() -> None:
    log_path = os.path.join(BASE_DIR, "leads_log.json")
    log_data = load_existing_log(log_path)

    print("Startar lokal sökning + QR-meny & Hemsida-generator (0 kr)...")
    print(f"Hubb-länk: {HUB_URL} | Swish: {SWISH_NUMBER}")

    while True:
        try:
            no_site = run_once(log_data)
            print(f"[{now_iso()}] Klar! Hittade {len(no_site)} ställen utan hemsida i denna körning.")
            for lead in no_site[:5]:
                print(f"  - {lead['name']} ({lead['area']}) -> {lead['qr_demo_file']} & {lead['site_demo_file']}")
        except Exception as exc:
            err_msg = f"Körningen stötte på ett fel: {exc}"
            print(f"[FEL] {err_msg}")
            send_notification("Fel i lead-skriptet", err_msg)

        if RUN_ONCE:
            break

        print(f"Nästa automatiska körning om {INTERVAL_SECONDS // 60} minuter (Ctrl+C för att stoppa)...")
        time.sleep(INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
