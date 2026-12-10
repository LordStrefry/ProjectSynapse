"""CORTEX: scientific reasoning, claim verification and evidence assessment.

* ``claims``     does the accessible text of a source support a specific claim? (quotes, locations, verdicts)
* ``certainty``  GRADE-inspired certainty of a body of evidence and the consensus category of a claim
* ``questions``  what kind of question this is, how complex, and which reasoning it needs
* ``workflow``   the staged investigation that coordinates the agents (SCHOLAR, CRITIC, FORGE, ...)
* ``service``    verification of the claims stored in the vault, written back through VaultFS

Everything here works without a language model. A model, when one is available and allowed, can refine a
verdict, but it never supplies quotes, numbers or citations: those are always copied from the sources by SYNAPSE.
"""

from .certainty import CERTAINTY_LEVELS, CONSENSUS_CATEGORIES, assess_certainty, consensus_category, knowledge_layer
from .claims import ClaimVerifier, EvidenceRecord, EvidenceText, aggregate_verdict

__all__ = [
    "CERTAINTY_LEVELS", "CONSENSUS_CATEGORIES", "ClaimVerifier", "EvidenceRecord", "EvidenceText",
    "aggregate_verdict", "assess_certainty", "consensus_category", "knowledge_layer",
]
