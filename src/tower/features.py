"""Model features: one definition shared by the training set generator and the Gold layer,
so training and serving cannot drift apart (no training/serving skew)."""

from __future__ import annotations

from dataclasses import asdict, dataclass

LOOKAHEAD_H = 48.0  # weather ahead is considered over the next 48 h of sailing
MIN_SPEED_KN = 4.0

FEATURES = [
    "remaining_nm",
    "progress",
    "avg_sog_kn",
    "hours_to_promise",
    "eta_h",
    "slack_h",
    "wave_now_m",
    "wind_now_kn",
    "wave_ahead_max_m",
    "wind_ahead_max_kn",
    "storm_cells_ahead",
    "dest_severity",
    "dest_congestion",
    "route_blocked",
    "carrier_reliability",
]

FEATURE_LABELS_FR = {
    "remaining_nm": "Distance restante",
    "progress": "Avancement du trajet",
    "avg_sog_kn": "Vitesse moyenne 24 h",
    "hours_to_promise": "Heures avant la date promise",
    "eta_h": "ETA à la vitesse actuelle",
    "slack_h": "Marge sur la date promise",
    "wave_now_m": "Houle actuelle",
    "wind_now_kn": "Vent actuel",
    "wave_ahead_max_m": "Houle maximale à venir",
    "wind_ahead_max_kn": "Vent maximal à venir",
    "storm_cells_ahead": "Cellules de tempête sur la route",
    "dest_severity": "Perturbation au port d'arrivée",
    "dest_congestion": "Navires en attente au port",
    "route_blocked": "Passage bloqué sur la route",
    "carrier_reliability": "Fiabilité du transporteur",
}


@dataclass(frozen=True)
class FeatureRow:
    remaining_nm: float
    progress: float
    avg_sog_kn: float
    hours_to_promise: float
    eta_h: float
    slack_h: float
    wave_now_m: float
    wind_now_kn: float
    wave_ahead_max_m: float
    wind_ahead_max_kn: float
    storm_cells_ahead: int
    dest_severity: int
    dest_congestion: int
    route_blocked: int
    carrier_reliability: float

    def as_dict(self) -> dict[str, float]:
        return {k: float(v) for k, v in asdict(self).items()}


def build_features(
    *,
    remaining_nm: float,
    route_length_nm: float,
    avg_sog_kn: float,
    hours_to_promise: float,
    wave_now_m: float,
    wind_now_kn: float,
    wave_ahead_max_m: float,
    wind_ahead_max_kn: float,
    storm_cells_ahead: int,
    dest_severity: int,
    dest_congestion: int,
    route_blocked: bool,
    carrier_reliability: float,
) -> FeatureRow:
    eta_h = remaining_nm / max(avg_sog_kn, MIN_SPEED_KN)
    return FeatureRow(
        remaining_nm=round(remaining_nm, 1),
        progress=round(1.0 - remaining_nm / route_length_nm, 4) if route_length_nm else 1.0,
        avg_sog_kn=round(avg_sog_kn, 2),
        hours_to_promise=round(hours_to_promise, 2),
        eta_h=round(eta_h, 2),
        slack_h=round(hours_to_promise - eta_h, 2),
        wave_now_m=round(wave_now_m, 2),
        wind_now_kn=round(wind_now_kn, 1),
        wave_ahead_max_m=round(wave_ahead_max_m, 2),
        wind_ahead_max_kn=round(wind_ahead_max_kn, 1),
        storm_cells_ahead=int(storm_cells_ahead),
        dest_severity=int(dest_severity),
        dest_congestion=int(dest_congestion),
        route_blocked=int(route_blocked),
        carrier_reliability=round(carrier_reliability, 3),
    )
