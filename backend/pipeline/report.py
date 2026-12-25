"""The case report: one self-contained HTML page that prints cleanly on A4 (or is saved as PDF by the browser).

It answers, in this order: what was found, who can identify the people behind it, what the evidence for each lead is,
how to read the figures, and which file and settings produced them. It contains no script and loads nothing. All values
that come from the traffic are escaped: an adversary chooses them.
"""

from __future__ import annotations

from datetime import datetime, timezone
from html import escape
from typing import Any, Iterable

from backend.ml.patterns import HOP_ROLES
from backend.ml.scoring import SIGNALS, count_of, points_as_shown, score_text

SIGNAL_NAMES = {"anomaly": "Unusual behaviour", "pattern": "Laundering structure", "taint": "Dirty money", "network": "Network traces"}
SIGNAL_COLOURS = {"anomaly": "#2a78d6", "pattern": "#1baf7a", "taint": "#4a3aa7", "network": "#e87ba4"}
FLOW_ROWS, WALLET_ROWS, IP_ROWS, REQUEST_ROWS = 14, 20, 8, 25

STYLE = """
@page { size: A4; margin: 16mm 14mm 18mm; }
* { box-sizing: border-box; }
body { margin: 0 auto; max-width: 184mm; padding: 10mm 4mm; color: #14181d; background: #fff; font: 10.5pt/1.45 system-ui, "Segoe UI", "Noto Sans", sans-serif; }
h1 { font-size: 21pt; line-height: 1.15; margin: 0 0 3mm; letter-spacing: -.01em; }
h2 { font-size: 14pt; margin: 10mm 0 2mm; padding-top: 3mm; border-top: 1.5pt solid #14181d; }
h3 { font-size: 10.5pt; margin: 5mm 0 1.5mm; }
p { margin: 0 0 2.5mm; max-width: 165mm; }
.muted, .note { color: #57606b; }
.note { font-size: 9pt; }
.facts { display: grid; grid-template-columns: repeat(3, 1fr); gap: 3mm 6mm; margin: 5mm 0 2mm; }
.facts dt { font-size: 8.5pt; color: #57606b; }
.facts dd { margin: 0; font-size: 13pt; font-weight: 600; }
.facts dd small { font-size: 9pt; font-weight: 400; color: #57606b; }
table { width: 100%; border-collapse: collapse; font-size: 8.8pt; margin: 1.5mm 0 3mm; }
thead { display: table-header-group; }
th { white-space: normal !important; text-align: left; font-weight: 600; color: #57606b; border-bottom: .8pt solid #14181d; padding: 1mm 2mm 1mm 0; vertical-align: bottom; }
td { border-bottom: .4pt solid #d5dae0; padding: 1.1mm 2mm 1.1mm 0; vertical-align: top; }
tr { break-inside: avoid; }
.num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
.time, .ip, .short { white-space: nowrap; font-variant-numeric: tabular-nums; }
.ip code { overflow-wrap: normal; }
table.fixed { table-layout: fixed; }
th.num { text-align: right; }
tbody.tx { break-inside: avoid; } tbody.tx td { border-bottom: 0; padding-top: .3mm; padding-bottom: .3mm; } tbody.tx tr:last-child td { border-bottom: .4pt solid #d5dae0; padding-bottom: 1.4mm; }
tbody.tx tr:first-child td { padding-top: 1.4mm; }
td code.id { font-size: 7.4pt; color: #57606b; }
tbody.tx code { font-size: 7.8pt; }
code { font: 8.4pt/1.35 ui-monospace, "Cascadia Mono", "DejaVu Sans Mono", monospace; overflow-wrap: anywhere; }
.level { display: inline-block; border: .8pt solid; border-radius: 2.2mm; padding: 0 1.6mm; font-size: 8pt; font-weight: 700; white-space: nowrap; }
.CRITICAL { color: #a11d1d; background: #fdeeee; } .HIGH { color: #9a3d0c; background: #fdf1e9; } .MEDIUM { color: #7a5200; background: #fdf6e0; } .LOW { color: #57606b; }
.bar { display: flex; gap: .5mm; height: 4mm; margin: 1.5mm 0; background: #eef1f4; border-radius: 1mm; overflow: hidden; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
.key { display: inline-block; width: 2.6mm; height: 2.6mm; border-radius: .6mm; margin-right: 1mm; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
.legend span.item { margin-right: 5mm; white-space: nowrap; }
ul.why { margin: 1mm 0 3mm; padding-left: 5mm; } ul.why li { margin-bottom: 1.6mm; }
.points { font-weight: 600; font-variant-numeric: tabular-nums; }
.lead { break-before: page; }
.lead h2 { display: flex; align-items: baseline; gap: 3mm; flex-wrap: wrap; }
footer { margin-top: 9mm; padding-top: 3mm; border-top: .8pt solid #14181d; font-size: 9pt; }
@media print { body { padding: 0; max-width: none; } .screen { display: none; } }
@media screen and (max-width: 640px) { .facts { grid-template-columns: repeat(2, 1fr); } table { display: block; overflow-x: auto; } }
"""


def _e(value: Any) -> str:
    return escape(str(value if value is not None else ""), quote=True)


def _code(value: Any) -> str:
    return f"<code>{_e(value)}</code>" if value else ""


def _btc(value: float) -> str:
    text = f"{float(value):,.8f}".rstrip("0").rstrip(".")
    return text if text not in ("", "-0") else "0"


def _time(value: str | float | None) -> str:
    if value is None or value == "":
        return ""
    when = datetime.fromtimestamp(value, tz=timezone.utc) if isinstance(value, (int, float)) else datetime.fromisoformat(value)
    return when.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _day(value: str | None) -> str:
    return datetime.fromisoformat(value).strftime("%d %b %Y").lstrip("0") if value else "unknown"


def _level(level: str) -> str:
    return f'<span class="level {_e(level)}">{_e(level)}</span>'


def _table(head: Iterable[tuple[str, str]], rows: Iterable[Iterable[str]], widths: str = "") -> str:
    """``head``: (title, css class) per column; the cells are ready-made HTML. ``widths``: column widths in percent."""
    columns = list(head)
    layout = f'<colgroup>{"".join(f"""<col style="width:{width}%">""" for width in widths.split())}</colgroup>' if widths else ""
    body = "".join("<tr>" + "".join(f'<td class="{css}">{cell}</td>' for (_, css), cell in zip(columns, row)) + "</tr>" for row in rows)
    return (f'<table{" class=fixed" if widths else ""}>{layout}<thead><tr>' + "".join(f'<th class="{css}">{_e(title)}</th>' for title, css in columns) + f"</tr></thead><tbody>{body}</tbody></table>")


def _place(item: dict[str, Any]) -> str:
    network = f"AS{item['asn']} {item.get('as_org') or ''}".strip() if item.get("asn") else ""
    return _e(", ".join(part for part in (item.get("country") or "", network) if part) or "unknown")


def _facts(items: Iterable[tuple[str, str, str]]) -> str:
    return '<dl class="facts">' + "".join(f"<div><dt>{_e(name)}</dt><dd>{_e(value)}{f' <small>{_e(extra)}</small>' if extra else ''}</dd></div>"
                                          for name, value, extra in items) + "</dl>"


def _requests(found: Any) -> str:
    """The two parties who can put a name to a lead: the provider of an IP, and the service that owns a deposit address."""
    parts = []
    ips = [found.ip_alert(ip) for ip in found.ips.index[(found.ips["risk_score"] >= 60) & (found.ips["originated"] > 0)]]
    ips = sorted((item for item in ips if item["role"] != "relay node"), key=lambda item: item["rank"])
    if ips:
        parts.append("<h3>Internet providers: who used these addresses at these times?</h3>")
        parts.append(_table((("IP address", ""), ("Provider", ""), ("First and last seen (UTC)", "time"), ("Transactions", "num"), ("Flagged wallets", "num"), ("Risk", "num")),
                            ([_code(item["ip"]), _place(item), f"{_time(item['first_seen'])}<br>{_time(item['last_seen'])}", f"{item['originated']:,}",
                              f"{item['flagged_wallets']} of {item['wallets']}", f"{score_text(item['risk_score'], 0)}"] for item in ips[:REQUEST_ROWS]), "19 29 24 11 11 6"))
        more = f" {len(ips) - REQUEST_ROWS} more are in the IP export." if len(ips) > REQUEST_ROWS else ""
        parts.append(f'<p class="note">The transactions of this operation came from these addresses, as far as the timing of their sightings shows. A VPN, Tor exit or hosting company can only name its customer.{more}</p>')
    wallets = found.wallets
    cash_out = wallets.index[(wallets["pattern_kind"] == "cash_out") & (wallets["risk_score"] >= 35)]
    cash_out = sorted(cash_out, key=lambda address: int(wallets.at[address, "rank"]))
    if cash_out:
        rows = []
        for address in cash_out[:REQUEST_ROWS]:
            received = found.flows.received.get(address, [])
            txs = [found.flows.txs[index] for index in received]
            total = sum(amount for tx in txs for other, amount in tx.outputs if other == address)
            latest = "".join(f'<br><code class="id">{_e(tx.txid)}</code>' for tx in reversed(txs[-2:]))
            rows.append([f"<strong>{_code(address)}</strong>{latest}" + (f'<br><span class="note">and {count_of(len(txs) - 2, "earlier deposit")}</span>' if len(txs) > 2 else ""),
                         _btc(total), f"{found.dirty_share(address):.0%}", f"{_time(txs[0].ts)}<br>{_time(txs[-1].ts)}"])
        parts.append("<h3>Exchanges and services: whose deposit address is this?</h3>")
        parts.append(_table((("Deposit address, with its latest transactions", ""), ("BTC received", "num"), ("Dirty", "num"), ("First and last (UTC)", "time")), rows, "61 13 7 19"))
        more = f" {len(cash_out) - REQUEST_ROWS} more are in the wallet export (tag cash-out)." if len(cash_out) > REQUEST_ROWS else ""
        parts.append(f'<p class="note">These addresses behave like customer deposits at a service. The service, not its customer, controls them, and it knows the account holder.{more}</p>')
    if not parts:
        return ""
    return "<section><h2>Who can identify the people behind the leads</h2>" + "".join(parts) + "</section>"


def _why(alert: dict[str, Any]) -> str:
    points, reason_points = points_as_shown(alert, digits=0)
    points = {name: value for name, value in points.items() if value}
    bar = "".join(f'<span style="width:{alert["contributions"][name]:.1f}%;background:{SIGNAL_COLOURS[name]}"></span>' for name in points)
    legend = "".join(f'<span class="item"><span class="key" style="background:{SIGNAL_COLOURS[name]}"></span>{SIGNAL_NAMES[name]} {value:.0f}</span>' for name, value in points.items())
    reasons = "".join(f"<li><strong>{_e(reason['label'])}</strong>" + (f' <span class="points">+{added:.0f} {"point" if added == 1 else "points"}</span>' if added else "")
                      + (f"<br>{_e(reason['detail'])}" if reason.get("detail") else "") + "</li>" for reason, added in list(zip(alert["reasons"], reason_points))[:6])
    return f'<div class="bar">{bar}</div><p class="legend note">{legend}<span class="item">of 100 risk points</span></p><ul class="why">{reasons}</ul>'


def _flow(found: Any, actor_id: str, members: list[str]) -> str:
    """The transactions of the actor's strongest structure (or its riskiest transactions), in time order."""
    refs = [ref for address in members[:200] for ref in found.wallets.at[address, "pattern_refs"] if ref[1] in HOP_ROLES and ref[0] in found.patterns]
    if refs:
        pattern = found.patterns[max(refs, key=lambda ref: ref[2])[0]]
        title, txids = pattern["summary"], pattern["txids"]
    else:
        indices = {index for address in members[:60] for index in (*found.flows.spent.get(address, ()), *found.flows.received.get(address, ()))}
        ranked = sorted((found.flows.txs[index].txid for index in indices), key=lambda txid: -float(found.transactions.at[txid, "risk_score"]))
        title, txids = "Its riskiest transactions", ranked[:FLOW_ROWS]
    txs = sorted((found.flows.txs[found.flows.by_txid[txid]] for txid in txids), key=lambda tx: tx.index)
    if not txs:
        return ""
    own = set(members)

    def side(word: str, items: list[tuple[str, float]]) -> list[str]:
        listed = sorted(items, key=lambda item: -item[1])
        lines = [f'<tr><td></td><td class="short">{word}</td><td>{_code(address)}{" *" if address in own else ""}</td><td class="num">{_btc(amount)}</td></tr>' for address, amount in listed[:3]]
        if len(listed) > 3:
            lines.append(f'<tr><td></td><td></td><td class="note">and {len(listed) - 3} more</td><td class="num">{_btc(sum(amount for _, amount in listed[3:]))}</td></tr>')
        return lines

    groups = "".join(f'<tbody class="tx"><tr><td class="time">{_time(tx.ts)}</td><td colspan="3"><code class="id">{_e(tx.txid)}</code></td></tr>'
                     + "".join(side("from", tx.inputs) + side("to", tx.outputs)) + "</tbody>" for tx in txs[:FLOW_ROWS])
    more = f" The first {FLOW_ROWS} of {len(txs)} transactions are shown." if len(txs) > FLOW_ROWS else ""
    return (f"<h3>Money flow</h3><p>{_e(title)}</p><table><thead><tr><th>Time (UTC)</th><th></th><th>Transaction and wallets</th><th class=\"num\">BTC</th></tr></thead>{groups}</table>"
            f'<p class="note">* a wallet of this actor.{more}</p>')


def _lead(found: Any, number: int, actor_id: str) -> str:
    detail = found.actor_detail(actor_id)
    top = detail["top_wallets"][0]["wallet_id"]
    alert = found.wallet_alert(top)
    members = found._lookups()["actor_wallets"].get(actor_id, [])
    parts = [f'<section class="lead"><h2><span>Lead {number}: actor {_e(actor_id)}</span>{_level(detail["risk_level"])}</h2>',
             f"<p>{count_of(detail['wallets'], 'wallet')} operated together, risk {score_text(detail['risk_score'], 0)} of 100, received {_btc(detail['received_value'])} BTC in all"
             + (f"; {count_of(detail['seed_wallets'], 'wallet')} of them known as illicit beforehand" if detail["seed_wallets"] else "; none of them was known as illicit beforehand") + ".</p>",
             f"<h3>Why its riskiest wallet is flagged</h3><p>{_code(top)}<br>Risk {score_text(alert['risk_score'], 0)} of 100, "
             + ("a known illicit wallet supplied by the investigator" if alert["is_seed"] else f"confidence that the lead is right {alert['confidence']:.0%}") + f".</p>{_why(alert)}"]
    context = [reason for reason in detail["reasons"] if reason["category"] != "seed"]
    if len(members) > 1 and context:
        parts.append("<h3>What the actor as a whole shows</h3><ul class=\"why\">" + "".join(f"<li>{_e(reason['label'])}.</li>" for reason in context[:5]) + "</ul>")
    parts.append(_flow(found, actor_id, members))
    if detail["ip_list"]:
        parts.append("<h3>IP addresses it broadcast from</h3>" + _table(
            (("IP address", "ip"), ("Country and network", ""), ("Transactions", "num"), ("Wallets on this IP", "num"), ("IP risk", "num")),
            ([_code(item["ip"]), _place(item), f"{item['count']:,}", f"{item['wallets_on_ip']:,}", f"{score_text(item['risk_score'], 0)}"] for item in detail["ip_list"][:IP_ROWS])))
        if len(detail["ip_list"]) > IP_ROWS:
            parts.append(f'<p class="note">{detail["ips"] - IP_ROWS} more addresses are in the dashboard.</p>')
    if len(members) > 1:
        parts.append("<h3>Wallets</h3>" + _table((("Address", ""), ("Risk", "num"), ("Level", "")),
                                                 ([_code(item["wallet_id"]), f"{score_text(item['risk_score'], 0)}", _level(item["risk_level"])] for item in detail["top_wallets"][:WALLET_ROWS])))
        if len(members) > WALLET_ROWS:
            parts.append(f'<p class="note">The {WALLET_ROWS} riskiest of {len(members):,} wallets; the others are in the wallet export.</p>')
    return "".join(part for part in parts if part) + "</section>"


def _provenance(found: Any, metadata: dict[str, Any], created: str) -> str:
    ingestion, made = found.ingestion or {}, found.provenance or {}
    source = ingestion.get("source") or {}
    rows: list[tuple[str, str]] = [("Capture", _e(metadata.get("filename") or source.get("name") or "unknown"))]
    if source.get("sha256"):
        rows.append(("SHA-256 of the capture", _code(source["sha256"])))
    if source.get("files"):
        rows.append(("Received in pieces", "<br>".join(f"{_e(item['name'])}: {item['rows']:,} rows, read {_time(item['at'])} UTC" + (f"<br>{_code(item['sha256'])}" if item.get("sha256") else "")
                                                       for item in source["files"][-40:])))
    rejected = ingestion.get("invalid_records", 0)
    rows += [("Rows", f"{ingestion.get('rows', 0):,} read, {rejected:,} unusable, {ingestion.get('duplicates', 0):,} duplicates, amounts in {_e(ingestion.get('amount_unit', 'BTC'))}"),
             ("Analysed", f"{_time(metadata['analyzed_at'])} UTC" if metadata.get("analyzed_at") else "while monitoring"),
             ("Software", f"Bitcoin Investigation Platform {_e(made.get('version', ''))}, detector contamination {made.get('contamination', '')}, random state {made.get('random_state', '')}")]
    geoip = made.get("geoip") or {}
    editions = [f"{item['name']}, built {item['built']}" if item.get("built") else item["name"] for item in (geoip.get("country"), geoip.get("asn")) if item]
    credit = " IP Geolocation by DB-IP (https://db-ip.com)." if any("DB-IP" in edition for edition in editions) else ""
    rows.append(("Location data", _e("; ".join(editions) + "." + credit) if editions else "Only what the capture itself contained"))
    rows.append((f"Known illicit wallets supplied ({len(found.seeds)})", "<br>".join(_code(seed) for seed in found.seeds[:40]) or "none"))
    rows.append(("Report created", f"{created} UTC"))
    return ("<section><h2>Where this report comes from</h2><table><tbody>" + "".join(f'<tr><td style="width:46mm">{_e(name)}</td><td>{value}</td></tr>' for name, value in rows)
            + '</tbody></table><p class="note">The same capture, settings and version give the same result.</p></section>')


METHOD = """<section><h2>How to read the figures</h2>
<p><strong>Risk (0 to 100)</strong> says how strong the evidence is. It combines four signals: behaviour that is statistically unusual, a place in a
laundering structure (peeling chain, layering, rapid pass-through, CoinJoin), money that can be traced to a known illicit wallet or a laundering
structure, and network traces such as shared IP addresses. The points of each signal are listed and add up to the risk. 80 and more is CRITICAL, 60 HIGH, 35 MEDIUM.</p>
<p><strong>Confidence</strong> is the estimated probability that the lead is right. It was calibrated on synthetic captures, because no labelled real capture was available.</p>
<p><strong>What can be wrong.</strong> Wallets are grouped by habits of wallet software and by shared infrastructure; two people using the same IP address and paying each
other can be mistaken for one actor. The origin of a transaction is the node that announced it first among those that were observed; if the sender's
own node was not observed, a relay can be mistaken for it. Payment processors and mixing for privacy resemble laundering.</p></section>"""


def case_report(found: Any, metadata: dict[str, Any], leads: int = 10, actor_ids: list[str] | None = None) -> str:
    """The report on the ``leads`` riskiest actors, or on the given ones."""
    actors, stats, ranges = found.actor_frame, found.overview["stats"], found.overview["actor_risk_distribution"]
    wallets = found.overview["risk_distribution"]
    high = actors[actors["risk_score"] >= 60]
    chosen = actor_ids if actor_ids is not None else list(high.sort_values("rank", kind="stable").index[:leads])
    name = metadata.get("filename") or "capture"
    created = _time(datetime.now(timezone.utc).timestamp())
    title = f"Case report: {name}" if actor_ids is None else f"Case report: actor {', '.join(chosen)}"
    without_seed = found.overview["flagged_actors"]["without_seed"]
    intro = (f"{stats['transactions']:,} transactions seen between {_day(stats['start_time'])} and {_day(stats['end_time'])} were analysed. "
             f"{count_of(len(high), 'actor')} (wallets operated together) reach{'es' if len(high) == 1 else ''} HIGH risk or above. "
             + (f"{without_seed} of them contain{'s' if without_seed == 1 else ''} none of the {count_of(len(found.seeds), 'wallet')} known as illicit beforehand: the analysis found them." if found.seeds
                else "No known illicit wallet was supplied, so all of them were found by the analysis."))
    parts = [f"<header><h1>{_e(title)}</h1><p>{_e(intro)}</p>",
             _facts([("Actors at HIGH or above", f"{len(high):,}", f"{ranges['CRITICAL']} critical"),
                     ("Wallets at HIGH or above", f"{wallets['CRITICAL'] + wallets['HIGH']:,}", f"of {stats['wallets']:,}"),
                     ("Laundering structures", f"{sum(found.overview['patterns'].values()):,}", ""),
                     ("Value moved", f"{stats['total_value']:,.0f} BTC", ""), ("Origin IP addresses", f"{stats['origin_ips']:,}", ""), ("Countries", f"{stats['countries']:,}", "")]),
             '<p class="note screen">To keep it as PDF, use the print command of the browser.</p></header>']
    if actor_ids is None:
        rows = []
        for number, actor_id in enumerate(chosen, start=1):
            item = found.actor_alert(actor_id)
            top = found.wallets.loc[item["top_wallet"]]
            finding = _e(item["top_reason"])
            rows.append([str(number), _e(actor_id), f"{_level(item['risk_level'])} {score_text(item['risk_score'], 0)}", "known" if top["is_seed"] else f"{item['confidence']:.0%}",
                         f"{item['wallets']:,}", _btc(round(item["received_value"], 4)), finding])
        parts.append("<section><h2>The leads</h2>" + (_table((("#", "num"), ("Actor", "short"), ("Risk", "short"), ("Confidence", "num"), ("Wallets", "num"), ("Received (BTC)", "num"), ("Strongest finding", "")), rows)
                                                       if rows else "<p>No actor reaches HIGH risk.</p>"))
        if len(high) > len(chosen):
            parts.append(f'<p class="note">The {len(chosen)} riskiest of {len(high)}; the others are in the dashboard and the exports.</p>')
        parts.append("</section>")
        parts.append(_requests(found))
    parts += [_lead(found, number, actor_id) for number, actor_id in enumerate(chosen, start=1)]
    parts += [METHOD, _provenance(found, metadata, created),
              "<footer>Investigative leads generated offline from the supplied capture. They are not proof of identity, ownership or criminal activity.</footer>"]
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{_e(title)}</title>'
            f"<style>{STYLE}</style></head><body>{''.join(parts)}</body></html>")


__all__ = ["case_report"]
