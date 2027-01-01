from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Sequence

import numpy as np

from .models import Activity, VibeAffinity

VIBES: list[tuple[str, str]] = [
    ("coffee_sweet", "Coffee & Treats"),
    ("food_drink", "Food & Dining"),
    ("outdoors_nature", "Outdoors & Nature"),
    ("arts_culture", "Arts & Culture"),
    ("nightlife_music", "Nightlife & Music"),
    ("games_active", "Games & Active"),
    ("shopping_browse", "Shops & Browsing"),
    ("wellness_chill", "Wellness & Chill"),
    ("landmarks_explore", "Landmarks & Sights"),
    ("entertainment_show", "Shows & Cinema"),
    ("social_hangout", "Social & Hangout"),
    ("creative_learning", "Creative & Curious"),
]

VIBE_INDEX: dict[str, int] = {vibe: idx for idx, (vibe, _) in enumerate(VIBES)}
VIBE_LABELS: dict[str, str] = dict(VIBES)

FEATURE_DIM = len(VIBES) + 10  # 12 vibes + 3 price + 3 duration + time_fit + quality + proximity + bias


def compute_time_fit(estimated_minutes: int, available_minutes: int) -> float:
    """Return a [0, 1] score for how well an activity's duration fits the user's available window."""
    if available_minutes <= 0:
        return 0.5
    if estimated_minutes <= available_minutes:
        # Prefer activities that use a meaningful portion of the available time
        ratio = estimated_minutes / max(available_minutes, 1)
        if ratio >= 0.45:
            return 1.0
        return max(0.35, 0.35 + (ratio / 0.45) * 0.65)
    # Penalize activities that run noticeably over the available time
    overrun_ratio = (estimated_minutes - available_minutes) / max(available_minutes, 1)
    return max(0.0, math.exp(-3.0 * overrun_ratio))


def extract_features(
    activity: Activity,
    available_minutes: int,
    distance_km: float | None = None,
) -> np.ndarray:
    """Map an Activity + request context into a fixed-length feature vector for the contextual bandit."""
    vec = np.zeros(FEATURE_DIM, dtype=np.float64)

    # 0..11: canonical vibes
    for vibe in activity.vibes:
        idx = VIBE_INDEX.get(vibe)
        if idx is not None:
            vec[idx] = 1.0

    offset = len(VIBES)
    # 12..14: price buckets
    if activity.price_level <= 1:
        vec[offset + 0] = 1.0
    elif activity.price_level == 2:
        vec[offset + 1] = 1.0
    else:
        vec[offset + 2] = 1.0

    # 15..17: duration buckets
    dur = activity.estimated_duration_min
    if dur <= 45:
        vec[offset + 3] = 1.0
    elif dur <= 135:
        vec[offset + 4] = 1.0
    else:
        vec[offset + 5] = 1.0

    # 18: time-window fit
    vec[offset + 6] = compute_time_fit(dur, available_minutes)

    # 19: normalized Bayesian quality rating
    vec[offset + 7] = float(np.clip((activity.bayesian_rating - 3.5) / 1.5, 0.0, 1.0))

    # 20: proximity score
    dist = distance_km if distance_km is not None else (activity.distance_km or 2.0)
    vec[offset + 8] = float(math.exp(-max(dist, 0.0) / 6.0))

    # 21: bias
    vec[offset + 9] = 1.0
    return vec


@dataclass
class BanditState:
    """Bayesian linear regression posterior N(A^-1 b, v^2 A^-1) for one user profile."""

    A: np.ndarray = field(default_factory=lambda: np.eye(FEATURE_DIM, dtype=np.float64))
    b: np.ndarray = field(default_factory=lambda: np.zeros(FEATURE_DIM, dtype=np.float64))
    n_updates: int = 0

    @classmethod
    def fresh(cls, lambda_reg: float = 1.0) -> "BanditState":
        return cls(
            A=np.eye(FEATURE_DIM, dtype=np.float64) * lambda_reg,
            b=np.zeros(FEATURE_DIM, dtype=np.float64),
            n_updates=0,
        )

    def mean(self) -> np.ndarray:
        return np.linalg.solve(self.A, self.b)

    def covariance(self) -> np.ndarray:
        cov = np.linalg.inv(self.A)
        # Symmetrize for numerical stability
        return 0.5 * (cov + cov.T)

    def update(self, x: np.ndarray, reward: float) -> None:
        self.A = self.A + np.outer(x, x)
        self.b = self.b + reward * x
        self.n_updates += 1

    def top_vibe_affinities(self, limit: int = 6) -> list[VibeAffinity]:
        mu = self.mean()
        affinities = [
            VibeAffinity(vibe=vibe, label=label, score=round(float(mu[idx]), 3))
            for idx, (vibe, label) in enumerate(VIBES)
        ]
        affinities.sort(key=lambda item: item.score, reverse=True)
        return affinities[:limit]

    def to_json(self) -> str:
        return json.dumps(
            {
                "dim": FEATURE_DIM,
                "A": self.A.tolist(),
                "b": self.b.tolist(),
                "n_updates": self.n_updates,
            }
        )

    @classmethod
    def from_json(cls, payload: str) -> "BanditState":
        data = json.loads(payload)
        if data.get("dim") != FEATURE_DIM:
            return cls.fresh()
        return cls(
            A=np.array(data["A"], dtype=np.float64),
            b=np.array(data["b"], dtype=np.float64),
            n_updates=int(data.get("n_updates", 0)),
        )


@dataclass
class ScoredCandidate:
    activity: Activity
    total_score: float
    mean_score: float
    exploration_bonus: float
    reasons: list[str]


def _sigmoid(value: float) -> float:
    clipped = max(-20.0, min(20.0, value))
    return 1.0 / (1.0 + math.exp(-clipped))


class ThompsonRecommender:
    """Linear Thompson Sampling contextual bandit with interpretable explanations."""

    def rank_candidates(
        self,
        state: BanditState,
        candidates: Sequence[Activity],
        available_minutes: int,
        adventure: float = 0.35,
        recent_penalties: dict[str, float] | None = None,
        rng: np.random.Generator | None = None,
    ) -> list[ScoredCandidate]:
        if not candidates:
            return []

        rng = rng or np.random.default_rng()
        penalties = recent_penalties or {}
        mu = state.mean()
        cov = state.covariance()

        # Exploration scale v controlled by the user's Adventure slider
        v = 0.05 + 0.65 * float(np.clip(adventure, 0.0, 1.0))
        theta = rng.multivariate_normal(mean=mu, cov=(v * v) * cov)

        scored: list[ScoredCandidate] = []
        for activity in candidates:
            dist = activity.distance_km if activity.distance_km is not None else 2.0
            x = extract_features(activity, available_minutes, dist)

            mean_pred = float(mu @ x)
            sampled_pred = float(theta @ x)
            exploration_bonus = sampled_pred - mean_pred

            # Quality + time-fit prior keeps cold-start recommendations strong
            time_fit = compute_time_fit(activity.estimated_duration_min, available_minutes)
            quality_prior = 0.40 * ((activity.bayesian_rating - 4.0) / 1.0) + 0.30 * time_fit
            penalty = float(penalties.get(activity.place_id, 0.0))

            total_score = sampled_pred + quality_prior - penalty
            reasons = self._build_reasons(
                activity=activity,
                mu=mu,
                n_updates=state.n_updates,
                exploration_bonus=exploration_bonus,
                available_minutes=available_minutes,
            )
            scored.append(
                ScoredCandidate(
                    activity=activity,
                    total_score=total_score,
                    mean_score=mean_pred + quality_prior,
                    exploration_bonus=exploration_bonus,
                    reasons=reasons,
                )
            )

        scored.sort(key=lambda item: item.total_score, reverse=True)
        return scored

    def rank_joint_candidates(
        self,
        state_a: BanditState,
        state_b: BanditState,
        candidates: Sequence[Activity],
        available_minutes: int,
        adventure: float = 0.25,
        rng: np.random.Generator | None = None,
    ) -> list[ScoredCandidate]:
        """Phase-2-ready joint scorer combining two user profiles via Nash social welfare."""
        if not candidates:
            return []

        rng = rng or np.random.default_rng()
        v = 0.05 + 0.50 * float(np.clip(adventure, 0.0, 1.0))

        mu_a, cov_a = state_a.mean(), state_a.covariance()
        mu_b, cov_b = state_b.mean(), state_b.covariance()
        theta_a = rng.multivariate_normal(mean=mu_a, cov=(v * v) * cov_a)
        theta_b = rng.multivariate_normal(mean=mu_b, cov=(v * v) * cov_b)

        scored: list[ScoredCandidate] = []
        for activity in candidates:
            dist = activity.distance_km if activity.distance_km is not None else 2.0
            x = extract_features(activity, available_minutes, dist)

            time_fit = compute_time_fit(activity.estimated_duration_min, available_minutes)
            quality_prior = 0.35 * ((activity.bayesian_rating - 4.0) / 1.0) + 0.25 * time_fit

            affinity_a = _sigmoid(float(theta_a @ x) + quality_prior)
            affinity_b = _sigmoid(float(theta_b @ x) + quality_prior)
            joint_utility = math.sqrt(affinity_a * affinity_b)

            mean_a = _sigmoid(float(mu_a @ x) + quality_prior)
            mean_b = _sigmoid(float(mu_b @ x) + quality_prior)
            mean_joint = math.sqrt(mean_a * mean_b)

            reasons = [
                f"Joint match for both profiles ({int(joint_utility * 100)}%)",
                f"Fits your {available_minutes} min window",
            ]
            if activity.rating is not None:
                reasons.insert(0, f"Rated {activity.rating:.1f}★ ({activity.user_rating_count:,} reviews)")

            scored.append(
                ScoredCandidate(
                    activity=activity,
                    total_score=joint_utility,
                    mean_score=mean_joint,
                    exploration_bonus=joint_utility - mean_joint,
                    reasons=reasons[:3],
                )
            )

        scored.sort(key=lambda item: item.total_score, reverse=True)
        return scored

    def _build_reasons(
        self,
        activity: Activity,
        mu: np.ndarray,
        n_updates: int,
        exploration_bonus: float,
        available_minutes: int,
    ) -> list[str]:
        reasons: list[str] = []

        if activity.rating is not None and activity.user_rating_count > 0:
            reasons.append(f"Rated {activity.rating:.1f}★ across {activity.user_rating_count:,} reviews")
        elif activity.rating is not None:
            reasons.append(f"Rated {activity.rating:.1f}★")

        # Personalization vs. exploration explanation
        best_vibe: tuple[str, float] | None = None
        for vibe in activity.vibes:
            idx = VIBE_INDEX.get(vibe)
            if idx is not None:
                score = float(mu[idx])
                if best_vibe is None or score > best_vibe[1]:
                    best_vibe = (vibe, score)

        if n_updates >= 2 and best_vibe is not None and best_vibe[1] > 0.12:
            reasons.append(f"Matches your taste for {VIBE_LABELS[best_vibe[0]]}")
        elif exploration_bonus > 0.18 and activity.vibes:
            vibe_label = VIBE_LABELS.get(activity.vibes[0], "something new")
            reasons.append(f"Wildcard pick to explore {vibe_label}")
        elif activity.vibes:
            vibe_label = VIBE_LABELS.get(activity.vibes[0], activity.primary_type_label)
            reasons.append(f"Top nearby {vibe_label.lower()} pick")

        if activity.estimated_duration_min <= available_minutes:
            reasons.append(f"~{activity.estimated_duration_min} min fits your {available_minutes} min window")
        else:
            reasons.append(f"~{activity.estimated_duration_min} min activity nearby")

        if activity.distance_km is not None:
            if activity.distance_km < 1.0:
                reasons.append(f"Just {int(activity.distance_km * 1000)} m away")
            else:
                reasons.append(f"{activity.distance_km:.1f} km away")

        return reasons[:4]
