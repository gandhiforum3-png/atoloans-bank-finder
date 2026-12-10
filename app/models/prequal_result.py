from dataclasses import asdict, dataclass
from typing import Optional


@dataclass
class PrequalResult:
    raw_xml: str
    result_code: Optional[str] = None
    result_description: Optional[str] = None
    score: Optional[int] = None
    tier: Optional[str] = None
    score_range: Optional[str] = None
    iframe_url: Optional[str] = None
    token: Optional[str] = None
    transid: Optional[str] = None
    monthly_debt: Optional[float] = None
    bureau: Optional[str] = None  # TU / XPN / EFX — what was asked of 700Credit

    def to_dict(self) -> dict:
        return asdict(self)

    def public_dict(self) -> dict:
        """The fields safe to return to an API caller."""
        return {
            "result_code": self.result_code,
            "result_description": self.result_description,
            "score": self.score,
            "tier": self.tier,
            "score_range": self.score_range,
            "bureau": self.bureau,
        }
