"""Unsupervised anomaly-detection ensemble with model-faithful feature attributions.

Three detectors with different inductive biases score every row:

* **Isolation Forest** — isolation depth in random trees (global, axis-aligned outliers).
* **Autoencoder** — a small bottleneck neural network (scikit-learn MLP trained to
  reconstruct its input); rows it cannot reconstruct break the usual correlations
  between features.
* **ECOD** — empirical-CDF outlier detection (Li et al., 2022): the summed negative
  log tail probability of each feature, choosing the tail by the feature's skew.
  It is parameter-free and its per-feature terms are directly interpretable.

Each detector's raw score is robust-standardised (median / IQR on the training
rows; the reconstruction error on a log scale, so that a few hopeless rows do not
drown out the other two detectors). The ensemble score is the percentile of their
mean, so a row that one detector finds extremely unusual still ranks high, and
``agreement`` is the share of detectors that place the row in their own top
``contamination`` fraction.

**One number off the scale.** The three detectors judge all features together, so a
transfer thousands of times larger than usual but ordinary in every other respect is
diluted: it ranks among the odd rows without standing out. A percentile cannot say
"far beyond" either, because every dataset has a top 0.1 %. :class:`ExtremeValueTest`
closes that gap. It looks at one magnitude at a time (value, fee, inputs, outputs) and
answers two questions an investigator would ask: how many times the usual size is it,
and is it alone up there? Both must hold, so the ordinary crowd of large transfers
that exchanges make is not mistaken for a series of outliers.

Attributions are computed by occlusion on the fitted models (robust-standardised
ensemble score): the average of the drop when a feature is reset to the training
median and the rise when only that feature is set on an otherwise median row. This
is the first/last-position approximation of a Shapley value and, unlike one-sided
occlusion, still credits features that are correlated with each other.
"""

from __future__ import annotations

import warnings

import numpy as np
import pandas as pd
from scipy.stats import skew
from sklearn.ensemble import IsolationForest
from sklearn.exceptions import ConvergenceWarning
from sklearn.neural_network import MLPRegressor
from sklearn.preprocessing import StandardScaler

from backend.ml.features import log_transform

DETECTORS = ("Isolation Forest", "Autoencoder", "ECOD")
DETECTOR_DESCRIPTIONS = {
    "Isolation Forest": "Random isolation trees; rows isolated in few splits are outliers.",
    "Autoencoder": "Bottleneck neural network trained to reconstruct normal behaviour; high reconstruction error is anomalous.",
    "ECOD": "Empirical-CDF tail probabilities per feature, skew-aware; parameter-free and per-feature interpretable.",
}


class ExtremeValueTest:
    """Lone values far beyond the usual range of a feature.

    For each magnitude the distance above the median is measured on a log scale, in units of the
    spread of the ordinary bulk (median to 90th percentile, at least a factor of three). In log-normal
    data the largest of ten thousand ordinary values reaches about 3 units, so the test starts at
    ``START`` and is certain at ``FULL``. The result is scaled down when many other rows are of similar
    size (at least half the value): a crowd is a habit of the dataset, not an outlier.
    """

    START, FULL = 3.0, 3.6
    MIN_ROWS = 20

    def __init__(self, columns: list[str]) -> None:
        self.columns = columns

    def score(self, frame: pd.DataFrame) -> pd.DataFrame:
        """Per row: ``extreme`` (0-1), and for the feature behind it its name, value, typical value and number of peers."""
        rows = len(frame)
        best = np.zeros(rows)
        feature = np.full(rows, "", dtype=object)
        value, typical, peers = np.zeros(rows), np.zeros(rows), np.zeros(rows)
        allowed = max(3.0, 0.001 * rows)  # how many others may share the height before it counts as a crowd
        for column in self.columns:
            values = frame[column].to_numpy(dtype=float)
            ordered = np.sort(values[values > 0])
            if ordered.size < self.MIN_ROWS:
                continue
            middle, upper = np.percentile(ordered, [50, 90])
            distance = np.log(np.maximum(values, middle) / middle) / max(np.log(upper / middle), np.log(3.0))
            reach = np.clip((distance - self.START) / (self.FULL - self.START), 0.0, 1.0)
            others = ordered.size - np.searchsorted(ordered, values / 2, side="left") - 1
            score = reach * np.clip(1 - (others - allowed) / (4 * allowed), 0.0, 1.0)
            better = score > best
            best = np.where(better, score, best)
            feature[better], value[better], typical[better], peers[better] = column, values[better], middle, others[better]
        return pd.DataFrame({"extreme": np.round(best, 4), "extreme_feature": feature, "extreme_value": value, "extreme_typical": typical,
                             "extreme_peers": peers}, index=frame.index)


class AnomalyEnsemble:
    def __init__(self, contamination: float = 0.05, random_state: int = 42) -> None:
        self.contamination = contamination
        self.random_state = random_state

    # ── fitting ─────────────────────────────────────────────────────────────
    def fit(self, frame: pd.DataFrame) -> "AnomalyEnsemble":
        self.columns = list(frame.columns)
        self.population = {column: np.sort(frame[column].to_numpy(dtype=float)) for column in self.columns}
        transformed = log_transform(frame)
        self.scaler = StandardScaler().fit(transformed.to_numpy())
        z = self._scale(transformed.to_numpy())
        self.median_z = np.median(z, axis=0)
        n_features = z.shape[1]
        self.iforest = IsolationForest(n_estimators=300, contamination="auto", random_state=self.random_state).fit(z)
        hidden = max(8, (2 * n_features) // 3)
        bottleneck = max(3, n_features // 4)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", ConvergenceWarning)
            # Trained on at most 6000 rows: anomalies are rare, so a sample describes normal behaviour as well.
            sample = z if len(z) <= 6000 else z[np.random.default_rng(self.random_state).choice(len(z), 6000, replace=False)]
            self.autoencoder = MLPRegressor(hidden_layer_sizes=(hidden, bottleneck, hidden), activation="tanh", alpha=1e-3,
                                            learning_rate_init=3e-3, batch_size="auto", max_iter=200, early_stopping=len(sample) >= 50,
                                            n_iter_no_change=8, random_state=self.random_state).fit(sample, sample)
        self.ecod_sorted = np.sort(z, axis=0)
        with warnings.catch_warnings():  # a feature that is the same everywhere has no skew
            warnings.simplefilter("ignore", RuntimeWarning)
            skews = np.nan_to_num(skew(z, axis=0), nan=0.0)
        self.ecod_right = skews >= 0
        raw = self._raw(z)
        self.train_sorted = {name: np.sort(values) for name, values in raw.items()}
        self.robust = {name: (float(np.median(values)), float(np.subtract(*np.percentile(values, [75, 25]))) or 1.0) for name, values in raw.items()}
        self.combined_sorted = np.sort(self._combined(raw))
        return self

    def _scale(self, values: np.ndarray) -> np.ndarray:
        return np.clip(np.nan_to_num(self.scaler.transform(values)), -8, 8)

    def _transform(self, frame: pd.DataFrame) -> np.ndarray:
        return self._scale(log_transform(frame[self.columns]).to_numpy())

    # ── scoring ─────────────────────────────────────────────────────────────
    def _ecod_terms(self, z: np.ndarray) -> np.ndarray:
        n = self.ecod_sorted.shape[0]
        terms = np.empty_like(z)
        for column in range(z.shape[1]):
            ordered = self.ecod_sorted[:, column]
            left = np.searchsorted(ordered, z[:, column], side="right") / n
            right = (n - np.searchsorted(ordered, z[:, column], side="left")) / n
            tail = right if self.ecod_right[column] else left
            terms[:, column] = -np.log(np.clip(tail, 1 / (n + 1), 1.0))
        return terms

    def _raw(self, z: np.ndarray) -> dict[str, np.ndarray]:
        reconstruction = self.autoencoder.predict(z)
        return {
            "Isolation Forest": -self.iforest.score_samples(z),
            "Autoencoder": np.log(np.mean((z - reconstruction) ** 2, axis=1) + 1e-6),
            "ECOD": self._ecod_terms(z).sum(axis=1),
        }

    def _percentile(self, name: str, values: np.ndarray) -> np.ndarray:
        ordered = self.train_sorted[name]
        return np.searchsorted(ordered, values, side="right") / len(ordered)

    def _combined(self, raw: dict[str, np.ndarray]) -> np.ndarray:
        return np.mean([(raw[name] - self.robust[name][0]) / self.robust[name][1] for name in DETECTORS], axis=0)

    def score(self, frame: pd.DataFrame) -> pd.DataFrame:
        z = self._transform(frame)
        raw = self._raw(z)
        result = pd.DataFrame(index=frame.index)
        threshold = 1 - self.contamination
        flags = []
        for name in DETECTORS:
            percentile = self._percentile(name, raw[name])
            result[f"{name} percentile"] = percentile
            flags.append(percentile >= threshold)
        combined = self._combined(raw)
        # Rank on the mean of robust-standardised scores, so how extreme a row is still counts.
        result["ensemble_percentile"] = np.searchsorted(self.combined_sorted, combined, side="right") / len(self.combined_sorted)
        result["agreement"] = np.mean(flags, axis=0)
        result["combined_raw"] = combined
        return result

    # ── explanations ────────────────────────────────────────────────────────
    def rarity(self, column: str, value: float) -> tuple[str, float]:
        """("high" or "low", share of the population at least this far out on that side).

        Ties count: when every tenth transaction has the value 1, a 1 is in the top 10 %, not the top 0.1 %.
        """
        ordered = self.population[column]
        at_least = 1 - np.searchsorted(ordered, value, side="left") / len(ordered)
        at_most = np.searchsorted(ordered, value, side="right") / len(ordered)
        return ("high", float(at_least)) if at_least <= at_most else ("low", float(at_most))

    def attributions(self, frame: pd.DataFrame, top: int = 6) -> list[list[dict[str, float | str]]]:
        """Occlusion attributions for each row: features whose reset lowers the ensemble score most."""
        if frame.empty:
            return []
        z = self._transform(frame)
        base = self._combined(self._raw(z))
        rows, features = z.shape
        columns = np.tile(np.arange(features), rows)
        positions = np.arange(rows * features)
        # Removal: reset one feature to the median. Correlated features mask each other here.
        removed = np.repeat(z, features, axis=0)
        removed[positions, columns] = self.median_z[columns]
        removal = (base.repeat(features) - self._combined(self._raw(removed))).reshape(rows, features)
        # Insertion: start from the median row and restore only that feature.
        reference = float(self._combined(self._raw(self.median_z[None, :]))[0])
        inserted = np.tile(self.median_z, (rows * features, 1))
        inserted[positions, columns] = z.reshape(-1)
        insertion = (self._combined(self._raw(inserted)) - reference).reshape(rows, features)
        # Averaging both is the first/last-position approximation of a Shapley value.
        drops = 0.5 * (removal + insertion)
        output = []
        values = frame[self.columns].to_numpy(dtype=float)
        for row in range(rows):
            positive = np.clip(drops[row], 0, None)
            total = positive.sum()
            items = []
            for index in np.argsort(-positive, kind="stable")[:top]:
                if positive[index] <= 0:
                    break
                side, share = self.rarity(self.columns[index], values[row, index])
                items.append({"feature": self.columns[index], "value": float(values[row, index]), "side": side, "share": round(share, 5),
                              "contribution": round(float(positive[index] / total), 4)})
            output.append(items)
        return output


__all__ = ["AnomalyEnsemble", "ExtremeValueTest", "DETECTORS", "DETECTOR_DESCRIPTIONS"]
