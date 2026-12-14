"""Fair Settle: the deterministic resolver (docs/RESOLVER.md)."""
from .engine import collect_bundle, resolve
from .rules import RULE_VERSION
from .types import EvidenceBundle, PolicyView, TermsDoc, TermsPool, Verdict

__all__ = ["resolve", "collect_bundle", "RULE_VERSION", "EvidenceBundle", "PolicyView", "TermsDoc", "TermsPool",
           "Verdict"]
