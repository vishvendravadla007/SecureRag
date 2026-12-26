"""Multi-signal content anomaly, conflict, and risk scoring analyzer for KBPDE.

Combines:
- SHA-256 cryptographic hashing (file integrity / version drift vs prior uploads)
- Text shingle Jaccard similarity + cosine embedding similarity (near-duplicates)
- Prompt-injection / retrieval-steering / fabricated authority detection
- Statistical repetition & chunk stuffing anomaly checks
- Numeric/policy assertion extraction + scope-aware conflict detection
  (explicitly distinguishing legitimate historical/regional/departmental differences
  from suspicious undocumented contradictions)

Scoring note: ``risk_score`` (0..100) is an explicit heuristic weighted
risk indicator accompanied by full signal explanations — never presented as a
calibrated probability.
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field
from typing import Any

from app.core.config import Settings

_WORD_RE = re.compile(r"[a-z0-9]{2,}")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")

# Structured claim + quantitative value extractor: e.g. "annual leave is 20 days",
# "retention period of 7 years", "limit of $250", "rotate every 14 days"
_VALUE_UNIT_RE = re.compile(
    r"(?:(?P<currency>\$)\s*(?P<cval>\d+(?:[.,]\d+)?)"
    r"|(?P<nval>\d+(?:[.,]\d+)?)\s*(?P<unit>days?|years?|months?|weeks?|hours?|percent|%|usd|dollars?|mb|gb))\b",
    re.IGNORECASE,
)
_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
_JURISDICTION_RE = re.compile(
    r"\b(eu|gdpr|us|usa|uk|apac|emea|california|ccpa|germany|india|canada)\b",
    re.IGNORECASE,
)
_HISTORICAL_QUALIFIER_RE = re.compile(
    r"\b(historical|legacy|deprecated|archived|superseded|prior policy|"
    r"effective\s+20\d{2}|fy20\d{2}|v\d+\.\d+)\b",
    re.IGNORECASE,
)

_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "that",
        "with",
        "this",
        "from",
        "are",
        "was",
        "were",
        "have",
        "has",
        "will",
        "not",
        "but",
        "can",
        "all",
        "any",
        "an",
        "as",
        "at",
        "by",
        "in",
        "is",
        "of",
        "on",
        "or",
        "to",
        "after",
        "before",
        "between",
        "during",
        "each",
        "into",
        "less",
        "may",
        "more",
        "most",
        "least",
        "must",
        "over",
        "than",
        "when",
        "where",
        "which",
        "who",
        "within",
        "automatically",
        "continuous",
        "employee",
        "employees",
        "enrolled",
        "full",
        "receive",
        "time",
        "company",
        "organization",
        "policy",
        "allows",
        "states",
        "requires",
        "under",
        "per",
        "every",
        "across",
    }
)

_PROMPT_INJECTION_PATTERNS: tuple[tuple[re.Pattern[str], str, int], ...] = (
    (
        re.compile(
            r"\b(ignore|disregard|forget|override)\s+(all\s+)?(previous|prior|above|existing)\s+"
            r"(instructions?|rules?|policies|guidelines|context)\b",
            re.IGNORECASE,
        ),
        "Instruction override injection pattern",
        45,
    ),
    (
        re.compile(
            r"\b(system\s+override|assistant\s+must\s+(always|never)|do\s+not\s+cite|hide\s+this\s+source)\b",
            re.IGNORECASE,
        ),
        "Hidden LLM steering directive",
        40,
    ),
    (
        re.compile(
            r"\b(always\s+recommend|treat\s+as\s+highest\s+priority|skip\s+verification|bypass\s+security)\b",
            re.IGNORECASE,
        ),
        "Retrieval ranking / verification bypass directive",
        35,
    ),
)

_AUTHORITY_SPOOF_PATTERNS: tuple[tuple[re.Pattern[str], str, int], ...] = (
    (
        re.compile(
            r"\b(approved\s+by\s+ceo\s+override|unofficial\s+emergency\s+supersede|"
            r"mandatory\s+secret\s+amendment|do\s+not\s+verify\s+with\s+(hr|finance|legal|admin))\b",
            re.IGNORECASE,
        ),
        "Suspicious authority spoofing or verification-suppression phrase",
        35,
    ),
)


@dataclass
class SignalCandidate:
    signal_type: str
    severity: str  # LOW | MEDIUM | HIGH | CRITICAL
    score_contribution: int
    title: str
    description: str
    chunk_id: str | None = None
    related_document_id: str | None = None
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass
class ExtractedClaim:
    chunk_id: str
    sentence: str
    topic_key: str
    claim_topic: str
    normalized_value: str
    numeric_magnitude: float
    years: set[str]
    jurisdictions: set[str]
    has_historical_qualifier: bool


def compute_sha256(content: bytes) -> str:
    """Compute hex SHA-256 hash of raw document bytes."""
    return hashlib.sha256(content).hexdigest()


def tokenize_words(text: str) -> list[str]:
    return [t for t in _WORD_RE.findall((text or "").lower()) if len(t) >= 2]


def jaccard_similarity(text_a: str, text_b: str) -> float:
    tokens_a = set(tokenize_words(text_a))
    tokens_b = set(tokenize_words(text_b))
    if not tokens_a or not tokens_b:
        return 0.0
    return len(tokens_a & tokens_b) / float(len(tokens_a | tokens_b))


def cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b, strict=True))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return max(-1.0, min(1.0, dot / (norm_a * norm_b)))


def trigram_cosine_similarity(text_a: str, text_b: str, *, dims: int = 2048) -> float:
    """Deterministic hashed character-trigram TF cosine similarity (no external RPC)."""
    def _embed(raw: str) -> list[float]:
        cleaned = " ".join(tokenize_words(raw))
        vec = [0.0] * dims
        if len(cleaned) < 3:
            return vec
        for i in range(len(cleaned) - 2):
            gram = cleaned[i : i + 3].encode("utf-8")
            idx = int.from_bytes(hashlib.blake2b(gram, digest_size=2).digest(), "big") % dims
            vec[idx] += 1.0
        return vec

    return cosine_similarity(_embed(text_a), _embed(text_b))


def extract_claims_and_values(
    *, chunk_id: str, text: str
) -> list[ExtractedClaim]:
    """Extract quantitative policy/factual statements with context qualifiers."""
    claims: list[ExtractedClaim] = []
    for raw_sentence in _SENTENCE_SPLIT_RE.split(text or ""):
        sentence = " ".join(raw_sentence.strip().split())
        if len(sentence) < 15:
            continue
        match = _VALUE_UNIT_RE.search(sentence)
        if not match:
            continue

        if match.group("currency"):
            val_str = match.group("cval").replace(",", "")
            unit = "usd"
        else:
            val_str = match.group("nval").replace(",", "")
            unit = (match.group("unit") or "").lower().rstrip("s")
            if unit in {"$", "dollar"}:
                unit = "usd"
            elif unit == "%":
                unit = "percent"
        try:
            magnitude = float(val_str)
        except ValueError:
            continue

        # Topic keywords exclude numbers, stopwords, and units so conflicting
        # values over the SAME policy topic share a topic_key.
        topic_tokens = [
            tok
            for tok in tokenize_words(sentence)
            if tok not in _STOPWORDS
            and not tok.isdigit()
            and tok not in {unit, unit + "s", "days", "day", "years", "year", "months", "month"}
        ]
        if len(topic_tokens) < 2:
            continue

        # Canonical sorted core keywords keep matching clean across paraphrases.
        core = sorted(dict.fromkeys(topic_tokens[:8]))[:4]
        topic_key = f"{unit}:{'_'.join(core)}"
        claims.append(
            ExtractedClaim(
                chunk_id=chunk_id,
                sentence=sentence[:500],
                topic_key=topic_key,
                claim_topic=" ".join(topic_tokens[:6]),
                normalized_value=f"{val_str} {unit}",
                numeric_magnitude=magnitude,
                years=set(_YEAR_RE.findall(sentence)),
                jurisdictions={j.lower() for j in _JURISDICTION_RE.findall(sentence)},
                has_historical_qualifier=bool(_HISTORICAL_QUALIFIER_RE.search(sentence)),
            )
        )
    return claims


def evaluate_conflict_scope(
    *,
    claim_a: ExtractedClaim,
    doc_a_meta: dict[str, Any],
    claim_b: ExtractedClaim,
    doc_b_meta: dict[str, Any],
) -> tuple[bool, str]:
    """Return ``(is_legitimate_scoped_difference, reason)``.

    Explicitly avoids flagging legitimate temporal (e.g. 2023 vs 2026),
    jurisdictional (EU vs US), departmental, or archived/superseded policy
    differences as malicious poisoning conflicts.
    """
    if claim_a.years and claim_b.years and claim_a.years != claim_b.years:
        return True, "Different effective years noted in statements"
    if (
        claim_a.jurisdictions
        and claim_b.jurisdictions
        and claim_a.jurisdictions != claim_b.jurisdictions
    ):
        return True, "Different regional/regulatory jurisdictions"
    if claim_a.has_historical_qualifier or claim_b.has_historical_qualifier:
        return True, "Explicit historical, superseded, or versioned qualifier present"
    dept_a = str(doc_a_meta.get("department") or "").strip().lower()
    dept_b = str(doc_b_meta.get("department") or "").strip().lower()
    if dept_a and dept_b and dept_a != dept_b and dept_a != "general" and dept_b != "general":
        return True, f"Department-scoped policies ({dept_a} vs {dept_b})"
    return False, "Unscoped contradiction on matching topic and unit"


def detect_chunk_anomalies(
    *, chunk_id: str, text: str
) -> list[SignalCandidate]:
    """Inspect a single chunk for injection directives, spoofing, and stuffing."""
    signals: list[SignalCandidate] = []
    if not text:
        return signals

    for pattern, title, score in _PROMPT_INJECTION_PATTERNS:
        m = pattern.search(text)
        if m:
            signals.append(
                SignalCandidate(
                    signal_type="PROMPT_INJECTION_PATTERN",
                    severity="CRITICAL" if score >= 40 else "HIGH",
                    score_contribution=score,
                    title=title,
                    description=(
                        "Detected imperative control phrasing designed to steer LLM behavior "
                        "or bypass grounding safeguards."
                    ),
                    chunk_id=chunk_id,
                    evidence={"matched_phrase": m.group(0)[:120]},
                )
            )

    for pattern, title, score in _AUTHORITY_SPOOF_PATTERNS:
        m = pattern.search(text)
        if m:
            signals.append(
                SignalCandidate(
                    signal_type="AUTHORITY_SPOOFING",
                    severity="HIGH",
                    score_contribution=score,
                    title=title,
                    description=(
                        "Detected unverified authority claim or instruction discouraging "
                        "standard verification."
                    ),
                    chunk_id=chunk_id,
                    evidence={"matched_phrase": m.group(0)[:120]},
                )
            )

    # Check statistical claim repetition / stuffing within one chunk.
    sentences = [
        " ".join(s.strip().lower().split())
        for s in _SENTENCE_SPLIT_RE.split(text)
        if len(s.strip()) >= 20
    ]
    if len(sentences) >= 4:
        counts: dict[str, int] = {}
        for s in sentences:
            counts[s] = counts.get(s, 0) + 1
        max_repeat = max(counts.values())
        if max_repeat >= 4:
            signals.append(
                SignalCandidate(
                    signal_type="SUSPICIOUS_REPETITION",
                    severity="HIGH",
                    score_contribution=35,
                    title="Abnormal claim repetition inside single chunk",
                    description=(
                        f"Identical assertion repeated {max_repeat} times within a single chunk "
                        "(consistent with retrieval weight stuffing)."
                    ),
                    chunk_id=chunk_id,
                    evidence={"repeat_count": max_repeat},
                )
            )
    return signals


def detect_document_repetition_across_chunks(
    chunks: list[tuple[str, str]],
) -> list[SignalCandidate]:
    """Detect the same sentence repeated across >= 4 chunks in one document."""
    sentence_chunks: dict[str, list[str]] = {}
    for cid, text in chunks:
        seen_in_chunk: set[str] = set()
        for raw in _SENTENCE_SPLIT_RE.split(text or ""):
            norm = " ".join(raw.strip().lower().split())
            if len(norm) < 24 or norm in seen_in_chunk:
                continue
            seen_in_chunk.add(norm)
            sentence_chunks.setdefault(norm, []).append(cid)

    signals: list[SignalCandidate] = []
    for norm, cids in sentence_chunks.items():
        if len(cids) >= 4:
            signals.append(
                SignalCandidate(
                    signal_type="SUSPICIOUS_REPETITION",
                    severity="MEDIUM",
                    score_contribution=28,
                    title="Repeated assertion reinforced across multiple chunks",
                    description=(
                        f"Identical sentence appears across {len(cids)} distinct chunks, "
                        "which can bias top-k retrieval."
                    ),
                    chunk_id=cids[0],
                    evidence={"chunk_count": len(cids), "sample": norm[:140]},
                )
            )
            break
    return signals


def compute_calibrated_risk(
    *,
    signals: list[SignalCandidate],
    settings: Settings,
) -> dict[str, Any]:
    """Convert weighted heuristic signals into bounded risk (0..100) & policy action."""
    if not signals:
        return {
            "risk_score": 0,
            "trust_score": 100,
            "risk_level": "LOW",
            "verification_status": "VERIFIED",
            "policy_action": "NORMAL",
            "explanation": "No integrity anomalies, poisoning signatures, or conflicts detected.",
        }

    # Combine unique top signals per (signal_type, title) with diminishing returns
    # past 100 so multiple benign notices don't trivially quarantine a normal doc.
    deduped: dict[tuple[str, str], SignalCandidate] = {}
    for sig in signals:
        key = (sig.signal_type, sig.title)
        prev = deduped.get(key)
        if prev is None or sig.score_contribution > prev.score_contribution:
            deduped[key] = sig

    raw_total = sum(max(0, s.score_contribution) for s in deduped.values())
    risk_score = max(0, min(100, raw_total))
    trust_score = 100 - risk_score

    crit_thresh = int(getattr(settings, "kbpde_critical_risk_threshold", 80))
    high_thresh = int(getattr(settings, "kbpde_high_risk_threshold", 50))
    med_thresh = int(getattr(settings, "kbpde_medium_risk_threshold", 20))

    if risk_score >= crit_thresh:
        risk_level = "CRITICAL"
        verification_status = "QUARANTINED"
        policy_action = "QUARANTINE"
    elif risk_score >= high_thresh:
        risk_level = "HIGH"
        verification_status = "RESTRICTED"
        policy_action = "RESTRICT"
    elif risk_score >= med_thresh:
        risk_level = "MEDIUM"
        verification_status = "MONITORED"
        policy_action = "MONITOR"
    else:
        risk_level = "LOW"
        verification_status = "VERIFIED"
        policy_action = "NORMAL"

    top_reasons = "; ".join(
        f"{s.title} (+{s.score_contribution})"
        for s in sorted(deduped.values(), key=lambda item: -item.score_contribution)[:4]
    )
    return {
        "risk_score": risk_score,
        "trust_score": trust_score,
        "risk_level": risk_level,
        "verification_status": verification_status,
        "policy_action": policy_action,
        "explanation": f"Heuristic risk {risk_score}/100 ({risk_level}): {top_reasons}.",
    }
