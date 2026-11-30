"""Idempotent seeding of rules from a YAML/JSON config file at startup."""

import json
import logging
from pathlib import Path

import yaml
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from rfam.ingestion.models import RuleRow, RuleSeedLog
from rfam.schemas import Rule

log = logging.getLogger("rfam.rules")


def load_rules_file(path: str) -> list[Rule]:
    p = Path(path)
    if not p.exists():
        log.warning("rules file %s not found; no rules seeded", path)
        return []
    raw = json.loads(p.read_text()) if p.suffix == ".json" else yaml.safe_load(p.read_text())
    items = raw.get("rules", []) if isinstance(raw, dict) else (raw or [])
    return [Rule.model_validate(item) for item in items]  # invalid config -> fail fast at startup


def seed_rules_from_file(session: Session, path: str) -> list[str]:
    """Insert each config rule only the first time it is ever seen.

    Rules already seeded once (tracked in rule_seed_log) are skipped, so API edits are not
    overwritten and API deletions are not resurrected on restart.
    """
    rules = load_rules_file(path)
    # serialize concurrent starts of several ingestion replicas
    session.execute(text("SELECT pg_advisory_xact_lock(hashtext('rfam-rule-seed'))"))
    seeded = []
    for rule in rules:
        if session.get(RuleSeedLog, rule.rule_id) is not None:
            continue
        session.execute(
            pg_insert(RuleRow)
            .values(
                rule_id=rule.rule_id,
                name=rule.name,
                type=rule.type,
                band_min_mhz=rule.band.min_mhz,
                band_max_mhz=rule.band.max_mhz,
                threshold_dbm=rule.threshold_dbm,
                min_duration_s=rule.min_duration_s,
                resolve_after_s=rule.resolve_after_s,
                severity=rule.severity,
                enabled=rule.enabled,
                version=1,
            )
            .on_conflict_do_nothing(index_elements=[RuleRow.rule_id])
        )
        session.add(RuleSeedLog(rule_id=rule.rule_id))
        seeded.append(rule.rule_id)
    session.commit()
    return seeded
