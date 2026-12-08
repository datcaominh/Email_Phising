"""ML Engine: tai model Random Forest va du doan rui ro phishing.

Module nay co 2 che do:
1. Neu ton tai file app/models/phishing_rf.pkl, he thong se dung model da train.
2. Neu chua train model, he thong dung heuristic fallback de MVP van chay duoc.
"""

from __future__ import annotations

import re
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List
from email.utils import parseaddr

import joblib


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MODEL_PATH = PROJECT_ROOT / "app" / "models" / "phishing_rf.pkl"
MODEL_DIR = PROJECT_ROOT / "app" / "models"
ACTIVE_MODEL_PATH = PROJECT_ROOT / "config" / "active_model.json"
TRUSTED_SENDERS_PATH = PROJECT_ROOT / "config" / "trusted_senders.json"
TRUSTED_SENDER_SCORE = 5.0
MODEL_FILES = {
    "rf": MODEL_DIR / "phishing_rf.pkl",
    "lr": MODEL_DIR / "phishing_lr.pkl",
    "mnb": MODEL_DIR / "phishing_mnb.pkl",
    "xgb": MODEL_DIR / "phishing_xgb.pkl",
}
MODEL_LABELS = {
    "rf": "Random Forest",
    "lr": "Logistic Regression",
    "mnb": "Multinomial Naive Bayes",
    "xgb": "XGBoost",
}


def get_available_models() -> list[str]:
    return [key for key, path in MODEL_FILES.items() if path.exists()]


def get_active_model_key() -> str:
    try:
        import json
        key = json.loads(ACTIVE_MODEL_PATH.read_text(encoding="utf-8")).get("model", "rf")
        return key if key in MODEL_FILES else "rf"
    except (OSError, ValueError, AttributeError):
        return "rf"


def set_active_model_key(key: str) -> None:
    import json
    if key not in MODEL_FILES:
        raise ValueError(f"Unknown model key: {key}")
    ACTIVE_MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    ACTIVE_MODEL_PATH.write_text(json.dumps({"model": key}, indent=2), encoding="utf-8")


def _trusted_sender_addresses() -> set[str]:
    try:
        data = json.loads(TRUSTED_SENDERS_PATH.read_text(encoding="utf-8"))
        return {str(address).strip().casefold() for address in data.get("senders", []) if str(address).strip()}
    except (OSError, ValueError, AttributeError, TypeError):
        return set()


def _apply_trusted_sender_policy(result: Dict[str, Any], email_data: Dict[str, Any]) -> Dict[str, Any]:
    sender_address = parseaddr(str(email_data.get("sender", "")))[1].strip().casefold()
    if not sender_address or sender_address not in _trusted_sender_addresses():
        return result

    adjusted = dict(result)
    signals = dict(result.get("signals") or {})
    signals["trusted_sender_override"] = {
        "matched_sender": sender_address,
        "original_score": result.get("score"),
        "policy_score": TRUSTED_SENDER_SCORE,
    }
    adjusted.update(
        score=TRUSTED_SENDER_SCORE,
        label=0,
        source=f"{result.get('source', 'model')}+trusted_sender_allowlist",
        signals=signals,
    )
    return adjusted


SUSPICIOUS_KEYWORDS = [
    "urgent",
    "verify",
    "password",
    "login",
    "suspended",
    "bank",
    "invoice",
    "payment",
    "wire transfer",
    "gift card",
    "reset",
    "security alert",
    "khẩn cấp",
    "xac minh",
    "xác minh",
    "mat khau",
    "mật khẩu",
    "dang nhap",
    "đăng nhập",
    "thanh toán",
    "tai khoan",
    "tài khoản",
]
HIGH_RISK_KEYWORDS = {
    "urgent",
    "verify",
    "password",
    "login",
    "suspended",
    "wire transfer",
    "gift card",
    "reset",
    "security alert",
    "khẩn cấp",
    "xac minh",
    "xác minh",
    "mat khau",
    "mật khẩu",
    "dang nhap",
    "đăng nhập",
}


def build_text_features(email_data: Dict[str, Any]) -> str:
    """Gop cac truong quan trong thanh mot chuoi dau vao cho TF-IDF."""
    sender = email_data.get("sender", "")
    receiver = email_data.get("receiver", "")
    subject = email_data.get("subject", "")
    body = email_data.get("body", "")
    urls = " ".join(email_data.get("urls") or [])
    return f"Sender: {sender}\nReceiver: {receiver}\nSubject: {subject}\nURLs: {urls}\nBody:\n{body}".strip()


def load_model(model_path: Path = DEFAULT_MODEL_PATH):
    """Tai pipeline da train; tra ve None neu chua co file model."""
    if not model_path.exists():
        return None
    return joblib.load(model_path)


def heuristic_score(text: str, urls: Iterable[str]) -> Dict[str, Any]:
    """Tinh diem fallback khi chua co model ML.

    Day khong phai model thay the training, chi giup giao dien demo duoc ngay.
    """
    lower_text = text.casefold()
    matched_keywords = [
        kw for kw in SUSPICIOUS_KEYWORDS
        if re.search(r"(?<!\w)" + re.escape(kw) + r"(?!\w)", lower_text)
    ]
    high_risk_keywords = [kw for kw in matched_keywords if kw in HIGH_RISK_KEYWORDS]
    contextual_keywords = [kw for kw in matched_keywords if kw not in HIGH_RISK_KEYWORDS]
    url_list = list(urls or [])
    suspicious_url_count = sum(
        1
        for url in url_list
        if re.search(r"(@|bit\.ly|tinyurl|login|verify|secure|account|\.ru|\.zip)", url, re.I)
    )

    base_score = 5
    high_risk_keyword_score = min(len(high_risk_keywords) * 4, 20)
    contextual_keyword_score = min(len(contextual_keywords) * 2, 12)
    url_score = min(len(url_list) * 4, 12)
    suspicious_url_score = min(suspicious_url_count * 15, 30)
    score = min(
        base_score
        + high_risk_keyword_score
        + contextual_keyword_score
        + url_score
        + suspicious_url_score,
        80,
    )

    return {
        "score": float(score),
        "label": int(score >= 60),
        "source": "heuristic_fallback",
        "signals": {
            "matched_keywords": matched_keywords[:10],
            "high_risk_keywords": high_risk_keywords[:10],
            "contextual_keywords": contextual_keywords[:10],
            "url_count": len(url_list),
            "suspicious_url_count": suspicious_url_count,
            "score_components": {
                "base": base_score,
                "high_risk_keywords": high_risk_keyword_score,
                "contextual_keywords": contextual_keyword_score,
                "urls": url_score,
                "suspicious_urls": suspicious_url_score,
            },
        },
    }


_MODEL_NOT_PROVIDED = object()


def predict_phishing(
    email_data: Dict[str, Any],
    model_path: Path | None = None,
    *,
    model_override: Any = _MODEL_NOT_PROVIDED,
) -> Dict[str, Any]:
    """Predict with the selected saved model and apply the shared heuristic guardrail."""
    text = build_text_features(email_data)
    if model_path is None:
        selected_key = get_active_model_key()
        model_path = MODEL_FILES[selected_key]
    else:
        selected_key = next((key for key, path in MODEL_FILES.items() if path == model_path), "rf")
    model = load_model(model_path) if model_override is _MODEL_NOT_PROVIDED else model_override

    if model is None:
        result = heuristic_score(text, email_data.get("urls") or [])
        return _apply_trusted_sender_policy(result, email_data)

    if isinstance(model, dict) and {"features", "classifier"}.issubset(model):
        X = model["features"].transform([text])
        if model.get("scaler") is not None:
            X = model["scaler"].transform(X)
        classifier = model["classifier"]
        probabilities = classifier.predict_proba(X)[0]
    else:
        # Backward compatibility for the original saved sklearn Pipeline.
        classifier = model
        probabilities = classifier.predict_proba([text])[0]
    phishing_class_index = list(classifier.classes_).index(1)
    model_probability = float(probabilities[phishing_class_index] * 100)
    heuristic_result = heuristic_score(text, email_data.get("urls") or [])
    heuristic_probability = float(heuristic_result["score"])
    content_only = " ".join(
        str(email_data.get(field, "") or "").strip()
        for field in ("subject", "body")
    ).strip()
    content_tokens = re.findall(r"[^\W_]+", content_only, flags=re.UNICODE)
    unique_token_ratio = (
        len({token.casefold() for token in content_tokens}) / len(content_tokens)
        if content_tokens
        else 0.0
    )
    compact_content = re.sub(r"[^\w]", "", content_only, flags=re.UNICODE).casefold()
    repeated_unit = bool(
        len(compact_content) >= 30
        and len(compact_content) <= 5000
        and re.fullmatch(r"(.{3,32})\1{2,}", compact_content)
    )
    repetitive_content = repeated_unit or (
        len(content_tokens) >= 4 and unique_token_ratio <= 0.35
    )
    heuristic_signals = heuristic_result.get("signals", {})
    has_attachments = bool(
        email_data.get("attachments")
        or email_data.get("attachment_names")
        or email_data.get("has_attachment")
    )
    short_content = len(content_only) <= 120 and len(content_tokens) <= 12
    low_information_email = (
        (short_content or repetitive_content)
        and not (email_data.get("urls") or [])
        and not re.search(r"https?://|www\.", content_only, flags=re.I)
        and not heuristic_signals.get("matched_keywords")
        and not has_attachments
    )

    # Guardrail hybrid: neu model hoc theo dataset cu nhung email co dau hieu
    # credential/urgency/URL ro rang, heuristic duoc phep nang diem rui ro.
    final_probability = max(model_probability, heuristic_probability)
    if low_information_email:
        # Sparse, very short messages can receive overconfident ML scores despite
        # having no actionable phishing evidence. Keep the conservative baseline.
        final_probability = heuristic_probability

    result = {
        "score": round(final_probability, 2),
        "label": int(final_probability >= 60),
        "source": (
            f"{MODEL_LABELS.get(selected_key, selected_key)}+low_evidence_filter"
            if low_information_email
            else f"{MODEL_LABELS.get(selected_key, selected_key)}+heuristic_guardrails"
        ),
        "signals": {
            "model_path": str(model_path),
            "model": selected_key,
            "classes": [int(cls) for cls in classifier.classes_],
            "model_score": round(model_probability, 2),
            "heuristic_score": round(heuristic_probability, 2),
            "heuristic_signals": heuristic_result.get("signals", {}),
            "low_information_override": low_information_email,
            "content_token_count": len(content_tokens),
            "repetitive_content": repetitive_content,
        },
    }
    return _apply_trusted_sender_policy(result, email_data)
