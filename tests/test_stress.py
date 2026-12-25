"""The detectors on traffic from a second, independent generator (``scripts/stress_test.py`` runs the full version)."""

import pytest

from scripts.stress_test import BACKGROUNDS, LOOKALIKES, measure


@pytest.fixture(scope="module", params=BACKGROUNDS)
def result(request):
    return measure(request.param, seed=21, count=900)


def test_planted_structures_are_found_and_flagged(result):
    for item in result["planted"]:
        if item["type"] in ("peeling_chain", "layering", "rapid_passthrough", "coinjoin"):
            assert item["detected"], item
            assert max(item["transaction_risk"], item["wallet_risk"]) >= 35, item


def test_innocent_traffic_is_left_alone(result):
    assert result["false_wallets"]["HIGH"] == 0 and result["false_transactions"]["HIGH"] == 0
    assert result["false_wallets"]["MEDIUM"] <= 0.02 * result["background_wallets"]
    assert result["false_transactions"]["MEDIUM"] <= 0.02 * result["background_transactions"]
    assert result["largest_entity_share"] < 0.1  # random co-spending does not melt everybody into one owner


def test_business_that_resembles_laundering_is_at_most_a_question(result):
    lookalikes = [item for item in result["planted"] if item["type"] in LOOKALIKES]
    assert len(lookalikes) == 2 * len(LOOKALIKES)
    assert all(item["highest_risk"] < 60 for item in lookalikes), lookalikes
