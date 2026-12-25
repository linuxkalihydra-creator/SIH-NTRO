"""Entity clustering: ownership heuristics plus graph-embedding communities.

**Who owns which addresses** (hard links, merged with union-find):

1. *Common-input ownership.* Addresses spent together as inputs of one transaction
   had to be signed by the same wallet. CoinJoin transactions are excluded because
   their inputs deliberately belong to different people, which is the main way this
   heuristic goes wrong.
2. *Change address.* The output that returns the unspent remainder belongs to the
   spender. An output is taken as change only when the evidence is unambiguous:

   * it is a brand-new address that receives exactly once in the dataset (wallets
     generate a fresh change address per spend), no input address is reused as an
     output (that reuse would itself be the change), and
   * either it is the *only* new address among the outputs - every other output
     pays an address that already existed - or it is the only output whose script
     type (P2PKH, P2SH, P2WPKH, P2TR) matches the inputs, since wallet software
     returns change in the type it spends from. This second clue is used only when the
     dataset bears it out, i.e. addresses spent together do share a type.

   When two outputs both qualify, nothing is linked: a wrong merge poisons every
   later conclusion about the entity, while a missed one only leaves it smaller.
3. *Change by elimination.* Some of those ties can still be settled. Once the
   first two heuristics have run, entities with very many counterparties stand
   out as services (exchanges, merchants, processors). A new output that such a
   service later sweeps together with its other addresses was a payment to it, so
   if exactly one other new one-time output remains, that one is the change. It is
   the same argument as "only new address among the outputs", with the payee
   recognised by what it does later instead of by having been seen before.

Every address records which heuristic and transaction attached it to its entity,
so the grouping can be audited.

**When the assumption itself fails.** Common-input ownership is an assumption about how
wallets work, and some datasets break it: test files that draw senders at random from a
small pool, or traffic full of unrecognised collaborative transactions. Every wrong link
joins two groups, so the damage does not stay local: nearly all wallets fuse into one
"owner", and whatever is suspicious about one of them is then held against all. Such a
group gives itself away, because its payments almost never leave it, while a real owner
pays other people. :func:`self_paying_entities` looks for exactly that. Groups that fail
the test are taken apart again and only addresses spent together more than once stay
linked; the overview reports it, so nobody mistakes the cautious grouping for a finding.

**Who operates which entities** (:func:`link_actors`): ownership heuristics cannot
join wallets that never spend together. Two entities are put in the same *actor*
when two independent clues agree: they broadcast from the same IP address; one pays
the other directly; or both pay into the same deposit address of a service (the same
exchange account). No clue is used alone.

**Where an entity sits in the money flow** (graph embeddings):

4. *Embeddings.* Entities become nodes of a weighted payment graph. DeepWalk
   is computed as an explicit matrix factorisation: truncated random walks are
   sampled, window co-occurrences are counted, turned into a positive PMI matrix
   and factorised with truncated SVD (Qiu et al., "Network Embedding as Matrix
   Factorization", WSDM 2018). Two entities with nearly the same vector deal with
   the same counterparties. When they also share an IP, they are most likely parts of
   one wallet that never spent together (:func:`likely_same_owner`). These pairs are
   *suggested* to the investigator, not merged: they are right about 99 times in 100,
   but evidence flows through a merged group, so the hundredth would put an innocent
   wallet on the lead list.
5. *Communities.* HDBSCAN on the leading principal components of the embeddings
   groups entities that occupy the same region of the payment graph and leaves the
   rest unassigned (``-1``). Communities get a graph of their own, without services
   and CoinJoins: an exchange deals with everybody, so with it in the graph nearly the
   whole capture is one community and no operation stands out. (The suggestions above
   need the full graph, because the counterparties two fragments of a wallet have in
   common are mostly services.) On large graphs the clustering is fitted on the
   best-connected entities and the remainder is assigned to the nearest community
   centre, which keeps the cost bounded.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field

import numpy as np
from scipy import sparse
from sklearn.cluster import HDBSCAN
from sklearn.decomposition import PCA, TruncatedSVD
from sklearn.preprocessing import normalize

from backend.correlation.flows import FlowIndex
from backend.ml.features import service_score

LINK_CO_SPEND = "co-spend"
LINK_CHANGE_ONLY_NEW = "change (only new address among the outputs)"
LINK_CHANGE_SCRIPT = "change (only output matching the input script type)"
LINK_CHANGE_ELIMINATION = "change (the other new outputs were payments to a service)"
LINK_STRUCTURE = "same laundering structure (peeling-chain remainder / layering legs)"
# The same in a sentence about one address; the transaction or structure that shows it is named after it.
ENTITY_LINK_TEXT = {
    LINK_CO_SPEND: "Spent together with other addresses of the entity, which takes the keys of all of them",
    LINK_CHANGE_ONLY_NEW: "Took the change of a payment by the entity: it was the only new address among the outputs",
    LINK_CHANGE_SCRIPT: "Took the change of a payment by the entity: it was the only output of the payer's address type",
    LINK_CHANGE_ELIMINATION: "Took the change of a payment by the entity: the other new outputs were payments to a service",
    LINK_STRUCTURE: "Moves the same money through a laundering structure as the entity's other addresses",
}
# An entity whose service score reaches this is treated as a service (exchange, merchant, processor).
SERVICE_LIMIT = 0.5
# A service address paid by more entities than this is a public payment address, not one customer's deposit address.
MAX_DEPOSITORS = 20
# One transaction heard at an IP that somebody else used at least RESIDENT_USES times says nothing about who sent it when the sender
# has more than ELSEWHERE_USES broadcasts in all: the node there most likely passed it on.
RESIDENT_USES = 2
ELSEWHERE_USES = 4
# An "owner" of at least this many addresses whose payments mostly go to itself is a grouping error, not an owner.
COLLAPSE_MIN_ADDRESSES = 10
COLLAPSE_MIN_PAYMENTS = 10
COLLAPSE_SELF_PAYING = 0.5
# Two entities on one IP whose embeddings are at least this similar are fragments of one wallet. This needs enough dimensions:
# with 16 every pair looks alike and the clue is no better than chance; with 64 it was right 99 times in 100 on labelled captures.
SAME_PLACE_SIMILARITY = 0.95
EMBEDDING_DIMENSIONS = 64
# Communities are drawn from the leading dimensions only: they describe the coarse layout of the network.
COMMUNITY_DIMENSIONS = 16
# Address types are used to recognise change only if co-spent addresses share a type at least this often (given enough cases to judge).
SCRIPT_TYPE_AGREEMENT = 0.7
SCRIPT_TYPE_MIN_CASES = 10
# Density clustering is fitted on at most this many entities; the rest join the nearest community.
MAX_DENSITY_POINTS = 12000


class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, item: str) -> str:
        self.parent.setdefault(item, item)
        root = item
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[item] != root:
            self.parent[item], item = root, self.parent[item]
        return root

    def union(self, left: str, right: str) -> bool:
        a, b = self.find(left), self.find(right)
        if a == b:
            return False
        self.parent[max(a, b)] = min(a, b)
        return True


@dataclass
class EntityClustering:
    entity_of: dict[str, str]
    members: dict[str, list[str]]
    excluded_coinjoins: int
    # address -> [heuristic, txid] that attached it to its entity (absent for addresses never linked)
    evidence: dict[str, list[str]] = field(default_factory=dict)
    link_counts: dict[str, int] = field(default_factory=dict)
    # Groups that failed the self-payment test and were taken apart: [{"addresses", "share", "self_paying"}], and the entities left of them
    collapsed: list[dict[str, float]] = field(default_factory=list)
    suspect_entities: set[str] = field(default_factory=set)

    def size(self, address: str) -> int:
        return len(self.members.get(self.entity_of.get(address, ""), [])) or 1


def _finish(flows: FlowIndex, forest: _UnionFind, excluded: int, evidence: dict[str, list[str]], counts: Counter) -> EntityClustering:
    groups: dict[str, list[str]] = defaultdict(list)
    for address in flows.addresses:
        groups[forest.find(address)].append(address)
    ordered = sorted(groups.values(), key=lambda items: (-len(items), flows.first_seen[items[0]]))
    position = {address: number for number, address in enumerate(flows.first_seen, start=1)}
    entity_of, members = {}, {}
    for addresses in ordered:
        # Named after its earliest address, so an entity keeps its number while a monitored capture grows around it.
        entity_id = f"E{min(position[address] for address in addresses)}"
        members[entity_id] = sorted(addresses)
        for address in addresses:
            entity_of[address] = entity_id
    return EntityClustering(entity_of, members, excluded, evidence, dict(counts))


def _repeated_pairs(flows: FlowIndex, exclude_txids: set[str], suspect: frozenset[str], times: int = 2) -> set[tuple[str, str]]:
    """Pairs of suspect addresses that were inputs of the same transaction at least ``times`` times."""
    seen: Counter = Counter()
    for tx in flows.txs:
        if tx.txid in exclude_txids:
            continue
        group = sorted(suspect.intersection(tx.input_addresses))
        if 1 < len(group) <= 60:  # a larger set is one sweep; its pairs say nothing about repetition
            seen.update((first, second) for position, first in enumerate(group) for second in group[position + 1:])
    return {pair for pair, count in seen.items() if count >= times}


def _co_spend(flows: FlowIndex, exclude_txids: set[str], forest: _UnionFind, evidence: dict[str, list[str]], counts: Counter,
              suspect: frozenset[str] = frozenset(), trusted_pairs: set[tuple[str, str]] | None = None) -> int:
    """Join the inputs of every transaction. Between ``suspect`` addresses only ``trusted_pairs`` are joined."""
    excluded = 0
    for tx in flows.txs:
        if tx.txid in exclude_txids:
            excluded += 1
            continue
        addresses = tx.input_addresses
        if suspect and not suspect.isdisjoint(addresses):
            group = sorted(set(addresses))
            for position, first in enumerate(group):
                for second in group[position + 1:]:
                    if (first, second) in (trusted_pairs or ()):
                        if forest.union(first, second):
                            counts[LINK_CO_SPEND] += 1
                        evidence.setdefault(first, [LINK_CO_SPEND, tx.txid])
                        evidence.setdefault(second, [LINK_CO_SPEND, tx.txid])
            continue
        for address in addresses[1:]:
            if forest.union(addresses[0], address):
                counts[LINK_CO_SPEND] += 1
            evidence.setdefault(address, [LINK_CO_SPEND, tx.txid])
        if len(addresses) > 1:
            evidence.setdefault(addresses[0], [LINK_CO_SPEND, tx.txid])
    return excluded


def self_paying_entities(flows: FlowIndex, clustering: EntityClustering, exclude_txids: set[str] | frozenset[str] = frozenset()) -> dict[str, float]:
    """Entities whose payments almost never leave them -> the share of payments that stay inside.

    Only transactions with at least two outputs are looked at: a sweep into one's own wallet is normal,
    but paying *and* taking change with every output staying inside means nobody was paid.
    """
    payments: Counter = Counter()
    inside: Counter = Counter()
    entity_of, members = clustering.entity_of, clustering.members
    for tx in flows.txs:
        if len(tx.outputs) < 2 or not tx.inputs or tx.txid in exclude_txids:
            continue
        spender = entity_of[tx.input_addresses[0]]
        if len(members[spender]) < COLLAPSE_MIN_ADDRESSES:
            continue
        payments[spender] += 1
        inside[spender] += all(entity_of[address] == spender for address in tx.output_addresses)
    return {entity: inside[entity] / count for entity, count in payments.items()
            if count >= COLLAPSE_MIN_PAYMENTS and inside[entity] / count > COLLAPSE_SELF_PAYING}


def script_types_identify_wallets(flows: FlowIndex, exclude_txids: set[str] | frozenset[str] = frozenset()) -> bool:
    """Do wallets in this dataset stick to one address type? Checked on addresses known to share an owner.

    Real wallet software creates one kind of address, so change can be told from a payment by its type. Test
    files often draw the type at random, and then the clue is wrong as often as it is right. Inputs spent
    together have one owner, so if they do not even agree among themselves, the type says nothing.
    """
    same = mixed = 0
    for tx in flows.txs:
        addresses = set(tx.input_addresses)
        if len(addresses) < 2 or tx.txid in exclude_txids:
            continue
        kinds = {flows.address_type(address) for address in addresses}
        if len(kinds) > 1:
            mixed += 1
        elif "" not in kinds:
            same += 1
    return same + mixed < SCRIPT_TYPE_MIN_CASES or same / (same + mixed) >= SCRIPT_TYPE_AGREEMENT


def change_output(flows: FlowIndex, tx, use_script_type: bool = True) -> tuple[str, str] | None:
    """(change address, heuristic) when exactly one output is unambiguously the spender's change."""
    outputs = tx.output_addresses
    if len(outputs) < 2 or not tx.inputs or len(set(outputs)) != len(outputs):
        return None
    inputs = set(tx.input_addresses)
    if inputs.intersection(outputs):  # an input address is reused as an output: that is the change
        return None
    fresh = [address for address in outputs if flows.first_seen.get(address) == tx.index]
    one_time = [address for address in fresh if len(flows.received.get(address, ())) == 1]
    if len(fresh) == 1 and len(one_time) == 1:
        return one_time[0], LINK_CHANGE_ONLY_NEW
    kinds = {flows.address_type(address) for address in inputs}
    if use_script_type and len(kinds) == 1 and "" not in kinds:
        kind = next(iter(kinds))
        matching = [address for address in outputs if flows.address_type(address) == kind]
        if len(matching) == 1 and matching[0] in one_time:
            return matching[0], LINK_CHANGE_SCRIPT
    return None


def common_input_ownership(flows: FlowIndex, exclude_txids: set[str]) -> EntityClustering:
    """Entities from the common-input-ownership heuristic alone."""
    forest, evidence, counts = _UnionFind(), {}, Counter()
    excluded = _co_spend(flows, exclude_txids, forest, evidence, counts)
    return _finish(flows, forest, excluded, evidence, counts)


def service_groups(flows: FlowIndex, owner_of: dict[str, str]) -> set[str]:
    """Groups (union-find roots) that deal with enough distinct counterparties to be a service."""
    partners: dict[str, set[str]] = defaultdict(set)
    for tx in flows.txs:
        senders = {owner_of[address] for address in tx.input_addresses}
        receivers = {owner_of[address] for address in tx.output_addresses}.difference(senders)
        for sender in senders:
            partners[sender].update(receivers)
        for receiver in receivers:
            partners[receiver].update(senders)
    return {group for group, others in partners.items() if service_score(len(others)) >= SERVICE_LIMIT}


def change_by_elimination(flows: FlowIndex, tx, owner_of: dict[str, str], group_size: dict[str, int], services: set[str]) -> str | None:
    """The one new output that is left when the other new outputs are known to be payments to a service.

    Only transactions whose new outputs are all one-time addresses are considered (any of them could be
    the change). Outputs owned by a service other than the spender are payments. If exactly one new
    output remains, and it is not already tied to addresses outside the spender's entity, it is the change.
    """
    outputs = tx.output_addresses
    if len(outputs) < 2 or not tx.inputs or len(set(outputs)) != len(outputs):
        return None
    if set(tx.input_addresses).intersection(outputs):
        return None
    fresh = [address for address in outputs if flows.first_seen.get(address) == tx.index]
    if len(fresh) < 2 or any(len(flows.received.get(address, ())) != 1 for address in fresh):
        return None
    spender = owner_of[tx.input_addresses[0]]
    left = [address for address in fresh if owner_of[address] == spender or owner_of[address] not in services]
    if len(left) != 1:
        return None
    survivor = left[0]
    if owner_of[survivor] != spender and group_size[owner_of[survivor]] > 1:
        return None  # co-owned with addresses that are not the spender's: leave it where it is
    return survivor


def cluster_entities(flows: FlowIndex, coinjoin_txids: set[str], use_change: bool = True,
                     structures: list[tuple[str, list[str]]] | None = None, use_elimination: bool = True) -> EntityClustering:
    """Entities from common-input ownership, change addresses and laundering structures.

    ``structures`` are (pattern id, addresses) groups that a detected peeling chain or layering
    structure shows to be one controller: the remainder of a peel *is* the spender's change, and
    funds that fan out and reconverge almost in full never left their owner's hands.
    CoinJoin transactions are excluded from the co-spend and change heuristics.

    Groups in which nearly every payment goes to the group itself are not owners. They are taken apart
    and rebuilt from repeated co-spends only; if even that collapses, from structures alone.
    """
    clustering = _link_owners(flows, coinjoin_txids, use_change, structures, use_elimination)
    suspect: frozenset[str] = frozenset()
    collapsed: list[dict[str, float]] = []
    for attempt in range(3):
        failing = self_paying_entities(flows, clustering, coinjoin_txids)
        if not failing:
            break
        if attempt == 0:
            total = max(len(clustering.entity_of), 1)
            collapsed = [{"addresses": len(clustering.members[entity]), "share": round(len(clustering.members[entity]) / total, 4), "self_paying": round(share, 4)}
                         for entity, share in sorted(failing.items(), key=lambda item: -len(clustering.members[item[0]]))]
        suspect = suspect.union(address for entity in failing for address in clustering.members[entity])
        trusted = _repeated_pairs(flows, coinjoin_txids, suspect) if attempt == 0 else set()
        clustering = _link_owners(flows, coinjoin_txids, use_change, structures, use_elimination, suspect, trusted)
    clustering.collapsed = collapsed
    clustering.suspect_entities = {clustering.entity_of[address] for address in suspect}
    return clustering


def _link_owners(flows: FlowIndex, coinjoin_txids: set[str], use_change: bool, structures: list[tuple[str, list[str]]] | None, use_elimination: bool,
                 suspect: frozenset[str] = frozenset(), trusted_pairs: set[tuple[str, str]] | None = None) -> EntityClustering:
    """One pass of the ownership heuristics; spenders in ``suspect`` are linked through ``trusted_pairs`` and structures only."""
    forest, evidence, counts = _UnionFind(), {}, Counter()
    excluded = _co_spend(flows, coinjoin_txids, forest, evidence, counts, suspect, trusted_pairs)
    unresolved = []
    if use_change:
        by_type = script_types_identify_wallets(flows, coinjoin_txids)
        for tx in flows.txs:
            if tx.txid in coinjoin_txids or (suspect and not suspect.isdisjoint(tx.input_addresses)):
                continue
            found = change_output(flows, tx, by_type)
            if found is None:
                unresolved.append(tx)
                continue
            address, heuristic = found
            if forest.union(tx.input_addresses[0], address):
                counts[heuristic] += 1
            evidence.setdefault(address, [heuristic, tx.txid])
    for pattern_id, addresses in structures or ():
        known = [address for address in addresses if address in flows.first_seen]
        for address in known[1:]:
            if forest.union(known[0], address):
                counts[LINK_STRUCTURE] += 1
        for address in known if len(known) > 1 else ():
            evidence.setdefault(address, [LINK_STRUCTURE, pattern_id])
    if use_change and use_elimination and unresolved:
        # Second pass, judged against the entities found so far (decisions do not depend on each other's order).
        owner_of = {address: forest.find(address) for address in flows.first_seen}
        group_size = Counter(owner_of.values())
        services = service_groups(flows, owner_of)
        if services:
            for tx in unresolved:
                address = change_by_elimination(flows, tx, owner_of, group_size, services)
                if address is None:
                    continue
                if forest.union(tx.input_addresses[0], address):
                    counts[LINK_CHANGE_ELIMINATION] += 1
                evidence.setdefault(address, [LINK_CHANGE_ELIMINATION, tx.txid])
    return _finish(flows, forest, excluded, evidence, counts)


@dataclass
class ActorGroups:
    """Entities joined into one actor by network and money-flow evidence together."""

    actor_of: dict[str, str]                 # entity id -> actor id ("A<n>", n of its earliest entity)
    members: dict[str, list[str]]            # actor id -> entity ids
    # entity id -> the link that attached it: {"kind", "txid", "with", "ip" ("" when no IP was needed)[, "address"]}
    evidence: dict[str, dict[str, str]]
    skipped_ips: list[str] = field(default_factory=list)   # IPs too widely shared to say anything
    link_counts: dict[str, int] = field(default_factory=dict)   # merges by kind of evidence


ACTOR_LINK_TEXT = {
    "payment": "broadcast from the same IP, and one pays the other directly",
    "deposit": "broadcast from the same IP, and both pay into the same service deposit address",
    "payment+deposit": "one pays the other directly, and both pay into the same service deposit address",
}


def link_actors(flows: FlowIndex, origins: list, entity_of: dict[str, str], exclude_txids: set[str] | frozenset[str] = frozenset(),
                service: dict[str, float] | None = None, max_entities_per_ip: int = 50, service_limit: float = SERVICE_LIMIT,
                max_depositors: int = MAX_DEPOSITORS, use_deposits: bool = True, suspect: set[str] | frozenset[str] = frozenset()) -> ActorGroups:
    """Group entities that are operated together: two independent clues must agree.

    No single clue is enough. Unrelated people share IPs (NAT, VPN exits, shared hosting), anyone pays
    anyone, and several people can pay one address. Three clues are used, and any two of them together
    describe one operator moving funds between its own wallets - the links the ownership heuristics
    cannot prove (ambiguous change, self-transfers to fresh addresses, a mule run from the operator's
    machines, an operator who hops between unrelated networks):

    * **same IP** - both broadcast transactions from the same IP address;
    * **payment** - one pays the other directly;
    * **deposit** - both pay into the same address of a service. Exchanges give each customer a deposit
      address, so wallets that fund one deposit address fund one account. Addresses paid by more than
      ``max_depositors`` entities are public payment addresses and say nothing.

    Entities are joined on *same IP + payment*, *same IP + deposit* or *payment + deposit*. Groups are
    grown to a fixed point, so an operator rotating through a pool of IPs is still assembled as its pool
    is discovered. One kind of shared IP does not count: somebody uses it regularly, and the other side was
    heard there a single time although it usually broadcasts from elsewhere. Anybody's node can pass on a
    stranger's transaction and be the first one heard; a victim must not end up in the operation it paid
    because that happened once.

    The clues must also be independent. A transaction signed by several owners has one origin IP, which says
    nothing about where each of them sits, so it is not counted as "same IP". And among ``suspect`` entities
    (the remains of a group that failed the self-payment test) everyone pays everyone, so two money ties are
    no evidence there and the IP clue is always required.

    ``origins`` is ``NetworkCorrelation.origins``; only confidently attributed, non-excluded transactions
    count. Service-like entities and IPs used by more than ``max_entities_per_ip`` entities are left out:
    co-hosted services and public proxies tell nothing about who controls what.
    """
    service = service or {}

    def is_service(entity: str) -> bool:
        return service.get(entity, 0.0) >= service_limit

    entity_ips: dict[str, Counter] = defaultdict(Counter)   # entity -> IP -> transactions broadcast from it
    ip_entities: dict[str, set[str]] = defaultdict(set)
    for tx in flows.txs:
        origin = origins[tx.index] if origins else None
        if origin is None or not origin.attributed or tx.txid in exclude_txids:
            continue
        spenders = {entity_of[address] for address in tx.input_addresses}
        if len(spenders) != 1:
            continue
        for entity in spenders:
            if not is_service(entity):
                entity_ips[entity][origin.ip] += 1
                ip_entities[origin.ip].add(entity)
    skipped = sorted(ip for ip, entities in ip_entities.items() if len(entities) > max_entities_per_ip)
    for ip in skipped:
        for entity in ip_entities[ip]:
            del entity_ips[entity][ip]
    pool = {entity: Counter(ips) for entity, ips in entity_ips.items()}   # the same for whole groups, as they grow
    nothing: Counter = Counter()

    def passed_on(visitor: Counter, resident: Counter, ip: str) -> bool:
        """Was ``visitor`` probably heard at ``ip`` only because the node of ``resident`` relayed its transaction?"""
        return visitor[ip] == 1 and resident[ip] >= RESIDENT_USES and visitor.total() > ELSEWHERE_USES

    def shared_ips(a: str, b: str) -> set[str]:
        """IPs that two groups have in common, unless the only one is probably a relayed transaction."""
        ours, theirs = pool.get(a, nothing), pool.get(b, nothing)
        if len(theirs) < len(ours):
            ours, theirs = theirs, ours
        shared = {ip for ip in ours if ip in theirs}
        if len(shared) == 1:
            ip = next(iter(shared))
            if passed_on(ours, theirs, ip) or passed_on(theirs, ours, ip):
                return set()
        return shared

    payments: dict[tuple[str, str], str] = {}                    # unordered pair -> first transaction in which one pays the other
    depositors: dict[str, dict[str, str]] = defaultdict(dict)    # service address -> paying entity -> its first deposit
    for tx in flows.txs:
        if tx.txid in exclude_txids:
            continue
        senders = {entity for entity in {entity_of[address] for address in tx.input_addresses} if not is_service(entity)}
        if not senders:
            continue
        for address in tx.output_addresses:
            receiver = entity_of[address]
            if is_service(receiver):
                if use_deposits:
                    for sender in senders:
                        depositors[address].setdefault(sender, tx.txid)
                continue
            for sender in senders:
                if sender != receiver:
                    payments.setdefault((sender, receiver) if sender < receiver else (receiver, sender), tx.txid)
    deposits: dict[tuple[str, str], tuple[str, str]] = {}        # unordered pair -> (a deposit transaction, the shared address)
    for address, paid_by in depositors.items():
        if 2 <= len(paid_by) <= max_depositors:
            entities = sorted(paid_by)
            for position, first in enumerate(entities):
                for second in entities[position + 1:]:
                    deposits.setdefault((first, second), (paid_by[first], address))

    forest = _UnionFind()
    evidence: dict[str, dict[str, str]] = {}
    counts: Counter = Counter()

    def join(first: str, second: str, link: dict[str, str]) -> None:
        a, b = forest.find(first), forest.find(second)
        forest.union(a, b)
        merged = pool.get(a, nothing) + pool.get(b, nothing)
        if merged:
            pool[forest.find(a)] = merged
        evidence.setdefault(first, {**link, "with": second})
        evidence.setdefault(second, {**link, "with": first})
        counts[link["kind"]] += 1

    # Two money ties need no network evidence.
    for pair, txid in payments.items():
        shared_address = deposits.get(pair)
        if shared_address is not None and suspect.isdisjoint(pair) and forest.find(pair[0]) != forest.find(pair[1]):
            join(pair[0], pair[1], {"kind": "payment+deposit", "txid": txid, "ip": "", "address": shared_address[1]})
    # One money tie needs the same IP. Merging enlarges a group's IP pool, which can enable further merges.
    ties = [(pair, txid, "payment", "") for pair, txid in payments.items()]
    ties += [(pair, txid, "deposit", address) for pair, (txid, address) in deposits.items() if pair not in payments]
    changed = True
    while changed:
        changed = False
        for (first, second), txid, kind, address in ties:
            a, b = forest.find(first), forest.find(second)
            if a == b:
                continue
            shared = shared_ips(a, b)
            if not shared:
                continue
            link = {"kind": kind, "txid": txid, "ip": min(shared)}
            if address:
                link["address"] = address
            join(first, second, link)
            changed = True
    groups: dict[str, list[str]] = defaultdict(list)
    for entity in dict.fromkeys(entity_of.values()):
        groups[forest.find(entity)].append(entity)
    def number(entity: str) -> int:
        return int(entity[1:])

    ordered = sorted(groups.values(), key=lambda items: (-len(items), min(map(number, items))))
    actor_of, members = {}, {}
    for entities in ordered:
        actor_id = f"A{min(map(number, entities))}"  # the number of its earliest entity
        members[actor_id] = entities
        for entity in entities:
            actor_of[entity] = actor_id
    return ActorGroups(actor_of, members, evidence, skipped, dict(counts))


def likely_same_owner(flows: FlowIndex, origins: list, entity_of: dict[str, str], actor_of: dict[str, str], embedding: dict[str, np.ndarray],
                      exclude_txids: set[str] | frozenset[str] = frozenset(), service: dict[str, float] | None = None,
                      suspect: set[str] | frozenset[str] = frozenset(), min_similarity: float = SAME_PLACE_SIMILARITY,
                      max_entities_per_ip: int = 50) -> list[dict[str, object]]:
    """Pairs of entities that are probably one owner although nothing proves it: suggestions for the investigator.

    Both broadcast from the same IP and their graph embeddings are nearly identical, i.e. random walks
    from both meet the same counterparties. Embedding similarity is only meaningful together with the IP:
    next to a direct payment it proves nothing, because paying somebody is itself what makes two entities
    neighbours. Pairs already in one actor are left out. Strongest first: ``{"a", "b", "ip", "similarity",
    "on_ip"}``, where ``on_ip`` is how many entities broadcast from that IP (fewer is stronger).
    """
    service = service or {}
    ip_entities: dict[str, set[str]] = defaultdict(set)
    for tx in flows.txs:
        origin = origins[tx.index] if origins else None
        if origin is None or not origin.attributed or tx.txid in exclude_txids:
            continue
        spenders = {entity_of[address] for address in tx.input_addresses}
        if len(spenders) == 1:
            entity = next(iter(spenders))
            if service.get(entity, 0.0) < SERVICE_LIMIT and entity not in suspect and entity in embedding:
                ip_entities[origin.ip].add(entity)
    found: dict[tuple[str, str], dict[str, object]] = {}
    for ip in sorted(ip_entities):
        entities = sorted(ip_entities[ip])
        if not 2 <= len(entities) <= max_entities_per_ip:
            continue
        vectors = np.stack([embedding[entity] for entity in entities])
        similarity = vectors @ vectors.T
        for first, second in zip(*np.nonzero(np.triu(similarity >= min_similarity, 1))):
            pair = (entities[first], entities[second])
            if actor_of.get(pair[0]) == actor_of.get(pair[1]):
                continue
            known = found.get(pair)
            if known is None or len(entities) < known["on_ip"]:
                found[pair] = {"a": pair[0], "b": pair[1], "ip": ip, "similarity": round(min(float(similarity[first, second]), 1.0), 4), "on_ip": len(entities)}
    return sorted(found.values(), key=lambda item: (item["on_ip"], -item["similarity"], item["a"], item["b"]))


def entity_graph(flows: FlowIndex, clustering: EntityClustering, exclude_txids: set[str] | frozenset[str] = frozenset(),
                 exclude: set[str] | frozenset[str] = frozenset()) -> tuple[list[str], sparse.csr_matrix]:
    """Undirected entity-to-entity graph weighted by the number of payments between them.

    Payments made by the transactions in ``exclude_txids``, from the entities in ``exclude`` or to them are left out;
    every entity keeps its row, so an excluded one is simply isolated.
    """
    entities = list(clustering.members)
    position = {entity: index for index, entity in enumerate(entities)}
    entity_of = clustering.entity_of
    weights: Counter = Counter()
    for tx in flows.txs:
        if tx.txid in exclude_txids:
            continue
        senders = {position[entity] for entity in {entity_of[address] for address in tx.input_addresses} if entity not in exclude}
        receivers = {position[entity] for entity in {entity_of[address] for address in tx.output_addresses} if entity not in exclude}
        for sender in senders:
            for receiver in receivers:
                if sender != receiver:
                    weights[(sender, receiver) if sender < receiver else (receiver, sender)] += 1
    if not weights:
        return entities, sparse.csr_matrix((len(entities), len(entities)))
    pairs = np.array(list(weights), dtype=np.int64)
    data = np.fromiter(weights.values(), dtype=np.float64, count=len(weights))
    matrix = sparse.coo_matrix((data, (pairs[:, 0], pairs[:, 1])), shape=(len(entities), len(entities)))
    return entities, (matrix + matrix.T).tocsr()


def deepwalk_embeddings(adjacency: sparse.csr_matrix, dimensions: int = EMBEDDING_DIMENSIONS, walks_per_node: int = 10, walk_length: int = 16,
                        window: int = 4, random_state: int = 42) -> np.ndarray:
    """DeepWalk-style embeddings from sampled walks, a PPMI co-occurrence matrix and truncated SVD."""
    n = adjacency.shape[0]
    if n == 0:
        return np.zeros((0, dimensions))
    rng = np.random.default_rng(random_state)
    adjacency = adjacency.tocsr()
    isolated = np.asarray(adjacency.sum(axis=1)).ravel() == 0
    # Isolated nodes walk in place so every row of the co-occurrence matrix is defined.
    adjacency = (adjacency + sparse.diags(isolated.astype(np.float64))).tocsr()
    degree = np.asarray(adjacency.sum(axis=1)).ravel()
    cumulative = np.cumsum(adjacency.data)
    row_offset = np.concatenate([[0.0], cumulative])[adjacency.indptr[:-1]]
    walkers = np.repeat(np.arange(n, dtype=np.int32), walks_per_node)
    walk = np.empty((walk_length, walkers.size), dtype=np.int32)  # one row per step
    walk[0] = current = walkers
    for step in range(1, walk_length):
        target = row_offset[current] + rng.random(current.size) * degree[current]
        edge = np.searchsorted(cumulative, target, side="right")
        edge = np.minimum(edge, adjacency.indptr[current + 1] - 1)
        walk[step] = current = adjacency.indices[edge]
    # Count each pair once, from the earlier to the later node, and add the transpose for the other direction.
    earlier = np.concatenate([walk[:-offset].ravel() for offset in range(1, window + 1)])
    later = np.concatenate([walk[offset:].ravel() for offset in range(1, window + 1)])
    counts = sparse.coo_matrix((np.ones(earlier.size), (earlier, later)), shape=(n, n)).tocsr()
    counts = (counts + counts.T).tocsr()
    # Pairs that co-occur once are mostly sampling noise; dropping them keeps the matrix sparse.
    counts.data[counts.data < 2] = 0
    counts.eliminate_zeros()
    total, sums = counts.sum(), np.asarray(counts.sum(axis=1)).ravel()
    row_of = np.repeat(np.arange(n), np.diff(counts.indptr))
    ppmi = counts  # same pattern of pairs, now with their positive pointwise mutual information
    ppmi.data = np.maximum(np.log(counts.data * total / (sums[row_of] * sums[counts.indices])), 0.0)
    ppmi.eliminate_zeros()
    components = max(2, min(dimensions, n - 1))
    if ppmi.nnz == 0 or n <= 2:
        return np.zeros((n, dimensions))
    svd = TruncatedSVD(n_components=components, n_iter=4, random_state=random_state)
    embedding = svd.fit_transform(ppmi)
    if components < dimensions:
        embedding = np.hstack([embedding, np.zeros((n, dimensions - components))])
    return embedding


def embed_entities(flows: FlowIndex, clustering: EntityClustering, random_state: int = 42) -> dict[str, np.ndarray]:
    """Unit embedding vector of every entity in the full payment graph; the dot product of two is their similarity (zeros without payments)."""
    entities, adjacency = entity_graph(flows, clustering)
    return dict(zip(entities, normalize(deepwalk_embeddings(adjacency, random_state=random_state)))) if entities else {}


def detect_communities(flows: FlowIndex, clustering: EntityClustering, exclude_txids: set[str] | frozenset[str] = frozenset(),
                       service: dict[str, float] | None = None, random_state: int = 42) -> dict[str, int]:
    """Entity -> community (0 is the largest, -1 = none), from the payments between entities that are not services.

    ``exclude_txids`` are the CoinJoins and ``service`` is each entity's service score; both would tie strangers together.
    """
    services = {entity for entity, score in (service or {}).items() if score >= SERVICE_LIMIT}
    entities, adjacency = entity_graph(flows, clustering, exclude_txids, services)
    community_of = {entity: -1 for entity in entities}
    degree = np.asarray(adjacency.sum(axis=1)).ravel() if adjacency.shape[0] else np.zeros(0)
    connected = np.flatnonzero(degree > 0)
    if connected.size < 10:
        return community_of
    # Entities without a payment left in this graph would each be an island of their own and take up the embedding's dimensions.
    embedding = deepwalk_embeddings(adjacency[connected][:, connected], random_state=random_state)
    # Density clustering degrades badly in many dimensions; cluster on the leading components.
    # Rounded, because the last decimals depend on the processor and would decide between entities that are equally far apart.
    vectors = np.round(PCA(n_components=min(8, connected.size - 1), random_state=random_state).fit_transform(normalize(embedding[:, :COMMUNITY_DIMENSIONS])), 5)
    fitted = np.arange(connected.size)
    if connected.size > MAX_DENSITY_POINTS:  # fit on the best-connected entities, assign the rest afterwards
        fitted = np.sort(np.argsort(-degree[connected], kind="stable")[:MAX_DENSITY_POINTS])
    min_size = max(5, int(round(fitted.size ** 0.5 / 3)))
    labels = np.full(connected.size, -1, dtype=np.int64)
    # min_samples=2 compares plain distances. More would replace many of them by one shared core distance, and the order in which
    # such ties are merged depends on the processor's sort instructions. The communities are just as good (docs/methods.md).
    labels[fitted] = HDBSCAN(min_cluster_size=min_size, min_samples=2, copy=True).fit_predict(vectors[fitted])
    if fitted.size < connected.size and (labels >= 0).any():
        labels = _assign_remaining(vectors, labels, fitted)
    # Number communities by size so community 0 is the largest.
    order = [label for label, _ in Counter(int(label) for label in labels if label >= 0).most_common()]
    renumber = {label: index for index, label in enumerate(order)}
    for node, label in zip(connected, labels):
        community_of[entities[node]] = renumber.get(int(label), -1)
    return community_of


def _assign_remaining(vectors: np.ndarray, labels: np.ndarray, fitted: np.ndarray) -> np.ndarray:
    """Give entities outside the density fit the label of the nearest community centre, if it is close enough."""
    found = np.unique(labels[labels >= 0])
    centres = np.vstack([vectors[fitted][labels[fitted] == label].mean(axis=0) for label in found])
    # A community's radius is the 90th percentile distance of its own members to the centre.
    radius = np.array([np.percentile(np.linalg.norm(vectors[fitted][labels[fitted] == label] - centre, axis=1), 90) for label, centre in zip(found, centres)])
    rest = np.setdiff1d(np.arange(vectors.shape[0]), fitted, assume_unique=True)
    result = labels.copy()
    for start in range(0, rest.size, 20000):
        chunk = rest[start:start + 20000]
        distance = np.linalg.norm(vectors[chunk][:, None, :] - centres[None, :, :], axis=2)
        nearest = distance.argmin(axis=1)
        close = distance[np.arange(chunk.size), nearest] <= radius[nearest]
        result[chunk[close]] = found[nearest[close]]
    return result


__all__ = ["EntityClustering", "ActorGroups", "link_actors", "likely_same_owner", "common_input_ownership", "cluster_entities", "self_paying_entities", "service_groups", "script_types_identify_wallets",
           "change_output", "change_by_elimination",
           "entity_graph", "deepwalk_embeddings", "embed_entities", "detect_communities", "LINK_CO_SPEND", "LINK_CHANGE_ONLY_NEW", "LINK_CHANGE_SCRIPT",
           "LINK_CHANGE_ELIMINATION", "LINK_STRUCTURE", "SERVICE_LIMIT", "MAX_DEPOSITORS", "SAME_PLACE_SIMILARITY",
           "ACTOR_LINK_TEXT", "ENTITY_LINK_TEXT"]
