"""Canonical dataset schema, column aliases and tolerant value coercion.

Every input row is one *network observation* of a transaction: a peer (``src_ip``)
relayed a transaction (``txid`` with its input/output addresses and amounts) to
another peer (``dst_ip``) at ``timestamp``. Datasets from different capture tools
name these fields differently and encode lists, timestamps and amounts in
different ways, so ingestion maps whatever it finds onto one canonical schema:

* column names are matched case-insensitively against an alias table
  (``tx_hash`` -> ``txid``, ``source_ip`` -> ``src_ip``, ``inputs`` -> ``input_addresses`` ...);
* a ``_sat`` / ``_satoshi`` suffix marks an amount column as satoshis;
* lists may be JSON arrays, Python-style lists, or ``;`` ``|`` ``,`` separated text;
* inputs/outputs may also be lists of ``{address, amount}`` objects;
* timestamps may be written in any of the ways listed in ``timestamps.py``;
* words that stand for "no value" (``N/A``, ``null``, ``nan`` ...) are read as an empty field;
* characters nobody can see (a line break, a zero-width space copied from a web page) are no part of an identifier, and an
  address or a transaction id in capitals is the same one as in small letters.
"""

from __future__ import annotations

import ast
import json
import re
from functools import lru_cache
from dataclasses import dataclass, field
from ipaddress import ip_address
from typing import Any
from unicodedata import category

from backend.ingestion.timestamps import format_timestamp, parse_timestamp

CANONICAL_FIELDS = (
    "timestamp", "src_ip", "dst_ip", "src_port", "dst_port", "txid",
    "input_addresses", "output_addresses", "input_amounts", "output_amounts",
    "fee", "script_type", "geo_country", "asn", "behavior_type",
)
OPTIONAL_EXTRA_FIELDS = ("block_height", "transaction_size")

# The minimum fields named in the problem statement. ``fee`` is derived when absent.
REQUIRED_FIELDS = (
    "timestamp", "src_ip", "dst_ip", "src_port", "dst_port", "txid",
    "input_addresses", "output_addresses", "input_amounts", "output_amounts", "fee",
)

ALIASES: dict[str, tuple[str, ...]] = {
    "timestamp": ("timestamp", "time", "ts", "datetime", "date_time", "date", "seen", "first_seen", "seen_time", "seen_at",
                  "observed_at", "observed_time", "capture_time", "captured_at", "event_time", "time_stamp", "received_time",
                  "received_at", "rx_time", "epoch", "unix_time", "unixtime", "time_utc", "timestamp_utc", "frame_time_epoch", "frame_time",
                  "frame_time_utc"),
    "src_ip": ("src_ip", "source_ip", "srcip", "sourceip", "ip_src", "src", "source", "src_addr", "source_address", "src_address",
               "sender_ip", "relay_ip", "peer_ip", "origin_ip", "from_ip", "saddr", "src_host", "source_host", "ip_source", "ipv6_src", "id_orig_h"),
    "dst_ip": ("dst_ip", "destination_ip", "dstip", "destip", "dest_ip", "ip_dst", "dst", "dest", "destination", "dst_addr",
               "destination_address", "dst_address", "receiver_ip", "to_ip", "daddr", "dst_host", "destination_host", "ip_destination", "ipv6_dst",
               "id_resp_h"),
    "src_port": ("src_port", "source_port", "srcport", "sourceport", "sport", "port_src", "src_prt", "tcp_srcport", "id_orig_p"),
    "dst_port": ("dst_port", "destination_port", "dstport", "destport", "dest_port", "destinationport", "dport", "port_dst", "dst_prt",
                 "tcp_dstport", "id_resp_p"),
    "txid": ("txid", "tx_id", "tx_hash", "txhash", "hash", "transaction_id", "transaction_hash", "transactionid",
             "transactionhash", "tx", "txn_id", "txn_hash"),
    "input_addresses": ("input_addresses", "input_address", "inputs", "input_addrs", "in_addresses", "in_addrs", "from_addresses",
                        "from_address", "sender_addresses", "sender_address", "input_wallets", "input_wallet", "source_wallets",
                        "sender_wallets", "from_wallets", "input_wallet_addresses", "vin", "senders", "inputs_addresses", "input"),
    "output_addresses": ("output_addresses", "output_address", "outputs", "output_addrs", "out_addresses", "out_addrs", "to_addresses",
                         "to_address", "receiver_addresses", "receiver_address", "recipient_addresses", "output_wallets",
                         "output_wallet", "dest_wallets", "destination_wallets", "to_wallets", "output_wallet_addresses", "vout",
                         "receivers", "recipients", "outputs_addresses", "output"),
    "input_amounts": ("input_amounts", "input_amount", "input_values", "input_value", "in_amounts", "in_values", "amounts_in",
                      "values_in", "input_btc", "inputs_value", "inputs_values", "inputs_amounts", "vin_values", "vin_value",
                      "input_amounts_btc", "input_values_btc"),
    "output_amounts": ("output_amounts", "output_amount", "output_values", "output_value", "out_amounts", "out_values", "amounts_out",
                       "values_out", "output_btc", "outputs_value", "outputs_values", "outputs_amounts", "vout_values", "vout_value",
                       "output_amounts_btc", "output_values_btc"),
    "fee": ("fee", "fees", "tx_fee", "txfee", "transaction_fee", "fee_btc", "miner_fee", "mining_fee"),
    "script_type": ("script_type", "scripttype", "script", "address_type", "addr_type", "output_script_type", "input_script_type",
                    "script_pubkey_type", "spk_type", "scriptpubkey_type"),
    "geo_country": ("geo_country", "country", "country_code", "geo", "src_country", "source_country", "geoip_country", "cc",
                    "geo_country_code", "country_iso", "iso_country", "geo_cc"),
    "asn": ("asn", "as_number", "asnum", "src_asn", "source_asn", "autonomous_system", "autonomous_system_number", "as_num", "geo_asn"),
    "behavior_type": ("behavior_type", "behaviour_type", "behavior", "behaviour", "label", "class", "category", "ground_truth",
                      "tx_label", "activity_type", "behavior_label", "behaviour_label"),
    "block_height": ("block_height", "height", "block", "blockheight", "block_number", "block_no"),
    "transaction_size": ("transaction_size", "tx_size", "size", "vsize", "size_bytes", "vbytes", "virtual_size", "tx_vsize"),
}
AMOUNT_FIELDS = ("input_amounts", "output_amounts", "fee")
# What programs write when they have nothing to write. Read as a value, "N/A" would be one wallet that deals with everybody.
NO_VALUE = frozenset({"n/a", "na", "nan", "none", "null", "nil", "undefined", "<na>", "-", "--", "?"})
# In a list of wallets these mean "no wallet" as well: freshly mined coins, or an output whose address the capture tool could not decode.
NO_WALLET = NO_VALUE | {"coinbase", "unknown", "nonstandard", "non-standard", "op_return"}
SATOSHI_SUFFIXES = ("_satoshis", "_satoshi", "_sats", "_sat")
SATOSHI = 1e-8
MAX_BTC = 21_000_000.0

_ALIAS_INDEX: dict[str, str] = {alias: canonical for canonical, aliases in ALIASES.items() for alias in aliases}
_KEY_CLEAN = re.compile(r"[^a-z0-9]+")
_AS_NUMBER = re.compile(r"AS([0-9]{1,10})\b", re.IGNORECASE)
_PORT = re.compile(r"[0-9]{1,5}")
_HEX_ID = re.compile(r"[0-9a-fA-F]{64}")
_BECH32_CAPITALS = ("BC1", "TB1", "BCRT1")
_INVISIBLE = ("Cc", "Cf", "Cs")  # control characters, format characters (zero width, text direction) and halves of a character
_QUOTES_WITHOUT_COMMA = re.compile(r"(?<=['\"])\s+(?=['\"])")
_ADDRESS_KEYS = ("address", "addr", "wallet", "wallet_address", "scriptpubkey_address", "script_pub_key_address", "prev_address", "addresses")
_NESTED_KEYS = ("prevout", "prev_out", "scriptpubkey", "script_pub_key")
_VALUE_KEYS = ("amount", "value", "btc", "amount_btc", "value_btc", "prev_value")
_VALUE_KEYS_SAT = ("value_sat", "amount_sat", "satoshis", "satoshi", "sats", "value_satoshi", "amount_satoshi")


@lru_cache(maxsize=4096)
def _clean_text(name: str) -> str:
    return _KEY_CLEAN.sub("_", name.strip().lower()).strip("_")


def clean_key(name: Any) -> str:
    """``'Source IP'`` / ``'sourceIp'`` -> ``'source_ip'`` / ``'sourceip'`` (both are in the alias table)."""
    return _clean_text(name if isinstance(name, str) else str(name))


@dataclass
class ColumnMapping:
    """Which source column feeds each canonical field, and which amount columns are in satoshis."""

    source: dict[str, str] = field(default_factory=dict)          # canonical -> source column
    satoshi: set[str] = field(default_factory=set)                # canonical amount fields given in satoshis
    unmapped: list[str] = field(default_factory=list)             # source columns nothing was mapped to
    time_part: str | None = None                                  # a separate time-of-day column next to a date column
    month_first: bool | None = None                               # the file writes 9/30/2026, not 30/9/2026 (see timestamps.py)

    def describe(self) -> dict[str, str]:
        described = {source: canonical for canonical, source in self.source.items()}
        if self.time_part:
            described[self.time_part] = "timestamp"
        return described


def map_columns(columns: Any) -> ColumnMapping:
    """Resolve a row's keys to canonical fields. Exact canonical names win over aliases."""
    mapping = ColumnMapping()
    alias_hits: dict[str, tuple[str, bool]] = {}
    for column in columns:
        if column is None:
            continue
        key = clean_key(column)
        satoshi = False
        canonical = _ALIAS_INDEX.get(key)
        if canonical is None:
            for suffix in SATOSHI_SUFFIXES:
                if key.endswith(suffix) and _ALIAS_INDEX.get(key[: -len(suffix)]) in AMOUNT_FIELDS:
                    canonical, satoshi = _ALIAS_INDEX[key[: -len(suffix)]], True
                    break
        if canonical is None:
            mapping.unmapped.append(str(column))
            continue
        exact = key == canonical
        if canonical in mapping.source and not (exact and not alias_hits[canonical][1]):
            mapping.unmapped.append(str(column))  # a second column for the same field: keep the first / the exact one
            continue
        if canonical in mapping.source:
            mapping.unmapped.append(mapping.source[canonical])
            mapping.satoshi.discard(canonical)
        mapping.source[canonical] = str(column)
        alias_hits[canonical] = (str(column), exact)
        if satoshi:
            mapping.satoshi.add(canonical)
    # "date" + "time" given as two columns: join them instead of dropping the time of day.
    keys = {clean_key(column): column for column in mapping.unmapped}
    stamp = clean_key(mapping.source.get("timestamp", ""))
    if stamp == "date" and "time" in keys:
        mapping.time_part = keys["time"]
    elif stamp == "time" and "date" in keys:
        mapping.source["timestamp"], mapping.time_part = keys["date"], mapping.source["timestamp"]
    if mapping.time_part:
        mapping.unmapped = [column for column in mapping.unmapped if column not in (mapping.time_part, mapping.source["timestamp"])]
    return mapping


# ── value coercion ──────────────────────────────────────────────────────────
def is_blank(value: Any) -> bool:
    if value is None or value == "":
        return True
    if isinstance(value, str):
        text = value.strip()
        return not text or (len(text) < 10 and text.lower() in NO_VALUE)
    return isinstance(value, (list, tuple, dict)) and not value


def visible(value: Any) -> str:
    """``value`` as one line of text without characters that nobody can see."""
    text = str(value).strip()
    if text.isprintable():
        return text
    return " ".join("".join(" " if char.isspace() else char for char in text if char.isspace() or category(char) not in _INVISIBLE).split())


def clean_address(value: Any) -> str:
    """An address as it is named everywhere here. QR codes carry a bech32 address in capitals; it is the same address."""
    text = visible(value)
    return text.lower() if text.startswith(_BECH32_CAPITALS) and text.isupper() else text


def clean_txid(value: Any) -> str:
    """A transaction id as it is named everywhere here: hexadecimal digits in small letters."""
    text = visible(value)
    return text.lower() if _HEX_ID.fullmatch(text) else text


def parse_list(value: Any) -> list[Any]:
    """Decode a list field that may be a list, an array written as text (JSON, Python, NumPy, PostgreSQL) or delimiter-separated text."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, dict):
        return [value]
    if not isinstance(value, str):
        return [value]
    text = value.strip()
    if not text:
        return []
    if text[0] + text[-1] in ("[]", "()", "{}"):
        try:
            decoded = json.loads(text)
            return decoded if isinstance(decoded, list) else [decoded]
        except (ValueError, RecursionError):
            pass
        try:
            # NumPy leaves the commas out; Python would read ['a' 'b'] as the one text 'ab'.
            decoded = ast.literal_eval(_QUOTES_WITHOUT_COMMA.sub(", ", text))
            if not isinstance(decoded, (set, frozenset)):  # a set has lost the order of its items; the text still has it
                return list(decoded) if isinstance(decoded, (list, tuple)) else [decoded]
        except (ValueError, SyntaxError, RecursionError, MemoryError):  # the last two: brackets nested thousands deep
            pass
        text = text[1:-1].strip()
        if not text:
            return []
    for delimiter in (";", "|", ","):
        if delimiter in text:
            return [part for part in (piece.strip().strip("'\"") for piece in text.split(delimiter)) if part]
    parts = text.split()
    return [part.strip("'\"") for part in parts] if len(parts) > 1 else [text.strip("'\"")]


def parse_amount(value: Any) -> float:
    """A non-negative float; raises ValueError for text that is not a number."""
    if isinstance(value, bool):
        raise ValueError("boolean is not an amount")
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        text = str(value).strip()
        if text.lower().endswith("btc"):
            text = text[:-3].strip()
        # "0,0005" is a decimal comma; in "1,234.5" and "1,234,567" the comma separates thousands.
        text = text.replace(",", "") if "." in text or text.count(",") > 1 else text.replace(",", ".")
        number = float(text)
    if number != number or number in (float("inf"), float("-inf")):
        raise ValueError("amount is not finite")
    return number


def parse_int(value: Any, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value != value or is_blank(value):  # NaN is how pandas writes a missing number
        return default
    text = str(value).strip()
    found = _AS_NUMBER.match(text)  # "AS15169", "AS15169 Google LLC"
    if found:
        return int(found[1])
    number = float(text)
    if number in (float("inf"), float("-inf")):
        raise ValueError("not a whole number")
    return int(number)


def split_endpoint(value: Any) -> tuple[str, int | None]:
    """``'1.2.3.4:8333'`` / ``'[2001:db8::1]:8333'`` -> (ip, port); a bare IP -> (ip, None); invalid -> ('', None)."""
    return _split_endpoint("" if value is None else str(value))


@lru_cache(maxsize=262144)  # a capture mentions the same few thousand IPs over and over
def _split_endpoint(value: str) -> tuple[str, int | None]:
    text = value.strip()
    if not text:
        return "", None
    port: int | None = None
    if text.startswith("[") and "]" in text:
        host, _, rest = text[1:].partition("]")
        if rest.startswith(":") and _PORT.fullmatch(rest[1:]):
            port = int(rest[1:])
        text = host
    elif text.count(":") == 1 and _PORT.fullmatch(text.rsplit(":", 1)[1]):
        text, raw_port = text.rsplit(":", 1)
        port = int(raw_port)
    try:
        return str(ip_address(text)), port
    except ValueError:
        return "", None


def _no_wallet(value: Any) -> bool:
    return is_blank(value) or (isinstance(value, str) and len(value) < 20 and value.strip().lower() in NO_WALLET)


def _party(item: dict[Any, Any], outer: bool = True) -> tuple[str, Any]:
    """(address, amount in BTC) of one input or output object: ``''`` when it names no wallet, ``None`` when it gives no amount.

    Nodes and block explorers put the address one level deeper than the amount (Bitcoin Core: ``value`` next to
    ``scriptPubKey.address``) or both of them there (Esplora: ``prevout``), so the two are looked for separately.
    """
    keys = {clean_key(key): key for key in item}

    def first(names: tuple[str, ...]) -> Any:
        return next((item[keys[name]] for name in names if name in keys and not is_blank(item[keys[name]])), None)

    address, amount = first(_ADDRESS_KEYS), first(_VALUE_KEYS)
    if amount is None:
        satoshis = first(_VALUE_KEYS_SAT)
        amount = None if satoshis is None else parse_amount(satoshis) * SATOSHI
    nested = next((item[keys[name]] for name in _NESTED_KEYS if name in keys and isinstance(item[keys[name]], dict)), None) if outer else None
    if nested:
        inner_address, inner_amount = _party(nested, outer=False)
        address, amount = address or inner_address, inner_amount if amount is None else amount
    if address is None:
        address = first(("id",))
    if isinstance(address, (list, tuple)):  # older nodes list the addresses of an output, nearly always one
        address = address[0]
    return "" if _no_wallet(address) else clean_address(address), amount


def split_parties(value: Any) -> tuple[list[str], list[Any] | None]:
    """Addresses from a list field, plus embedded amounts when items are ``{address, amount}`` objects.

    Returns (addresses, amounts or None), one entry per input or output; the address is ``''`` where the file names no
    wallet, so that the amounts still belong to the right ones. Embedded amounts under a ``*_sat`` key are converted to
    BTC here, item by item; amounts under a plain ``value`` / ``amount`` key are returned as given.
    """
    items = [part for item in parse_list(value) for part in (item if isinstance(item, (list, tuple)) else (item,))]
    if not any(isinstance(item, dict) for item in items):
        return ["" if _no_wallet(item) else clean_address(item) for item in items], None
    parties = [_party(item) if isinstance(item, dict) else ("" if _no_wallet(item) else clean_address(item), None) for item in items]
    addresses, amounts = [address for address, _ in parties], [amount for _, amount in parties]
    return addresses, None if all(amount is None for amount in amounts) else [0 if amount is None else amount for amount in amounts]


def address_type(address: str) -> str:
    """Script type implied by a Bitcoin address' prefix ('' when it is not a recognisable address)."""
    if not address:
        return ""
    lowered = address.lower()
    if lowered.startswith(("bc1p", "tb1p", "bcrt1p")):
        return "P2TR"
    if lowered.startswith(("bc1q", "tb1q", "bcrt1q")):
        return "P2WSH" if len(address) > 50 else "P2WPKH"
    if not 26 <= len(address) <= 35:
        return ""
    if address[0] == "1" or address[0] in "mn":
        return "P2PKH"
    if address[0] in "32":
        return "P2SH"
    return ""


__all__ = [
    "CANONICAL_FIELDS", "OPTIONAL_EXTRA_FIELDS", "REQUIRED_FIELDS", "ALIASES", "AMOUNT_FIELDS", "SATOSHI", "MAX_BTC", "ColumnMapping",
    "map_columns", "clean_key", "is_blank", "parse_timestamp", "format_timestamp", "parse_list", "parse_amount", "parse_int",
    "split_endpoint", "split_parties", "address_type", "visible", "clean_address", "clean_txid",
]
