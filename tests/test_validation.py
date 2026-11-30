import pytest
from pydantic import ValidationError

from rfam.schemas import ObservationIn, Rule, RuleBody

VALID = {
    "sensor_id": "sensor-03",
    "timestamp": "2026-10-06T10:15:30Z",
    "frequency_mhz": 2437.0,
    "bandwidth_khz": 20000,
    "power_dbm": -42.5,
    "location": {"lat": 32.08, "lon": 34.78},
}


def test_valid_observation_parses_utc():
    obs = ObservationIn.model_validate(VALID)
    assert obs.timestamp.utcoffset().total_seconds() == 0


@pytest.mark.parametrize(
    "patch",
    [
        {"frequency_mhz": 0.5},
        {"frequency_mhz": 6000.1},
        {"bandwidth_khz": 0},
        {"bandwidth_khz": -5},
        {"power_dbm": -150.1},
        {"power_dbm": 30.5},
        {"power_dbm": "-40"},  # strings are not silently coerced
        {"timestamp": "2026-10-06T10:15:30"},  # naive
        {"timestamp": "2026-10-06T10:15:30+02:00"},  # not UTC
        {"timestamp": "yesterday"},
        {"timestamp": 1700000000},
        {"location": {"lat": 91, "lon": 0}},
        {"sensor_id": ""},
        {"unexpected": 1},
    ],
)
def test_invalid_observations_rejected(patch):
    with pytest.raises(ValidationError):
        ObservationIn.model_validate({**VALID, **patch})


@pytest.mark.parametrize("field", list(VALID))
def test_all_fields_required(field):
    data = dict(VALID)
    data.pop(field)
    with pytest.raises(ValidationError):
        ObservationIn.model_validate(data)


def test_rule_band_must_be_ordered():
    with pytest.raises(ValidationError):
        RuleBody.model_validate(
            {
                "name": "x",
                "band": {"min_mhz": 2500, "max_mhz": 2400},
                "threshold_dbm": -50,
                "min_duration_s": 10,
                "resolve_after_s": 60,
                "severity": "HIGH",
            }
        )


def test_rule_example_from_spec():
    rule = Rule.model_validate(
        {
            "rule_id": "rule-ism-high-power",
            "name": "High power in protected ISM band",
            "type": "power_threshold",
            "band": {"min_mhz": 2400.0, "max_mhz": 2483.5},
            "threshold_dbm": -50.0,
            "min_duration_s": 10,
            "resolve_after_s": 60,
            "severity": "HIGH",
            "enabled": True,
        }
    )
    assert rule.enabled
