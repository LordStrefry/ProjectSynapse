"""The specialised intellectual agents.

Agents are *roles*, not separate models: each is a persona, a default research mode, a model tier and
a set of permissions applied to the same pipeline. That keeps them cheap (no multi-agent loops unless
they help) and makes their behaviour inspectable. Deterministic safeguards never depend on the
persona text: SENTINEL is enforced in code whichever agent is speaking.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Agent:
    key: str
    name: str
    role: str
    description: str
    persona: str
    default_mode: str = "standard"
    tier: str | None = None           # None: use the research mode's tier
    research: bool = True             # may consult external sources
    external_ai: bool = True          # may use external AI providers (subject to SENTINEL)
    writes_knowledge: bool = True     # integrates durable knowledge into the vault
    color: str = "#22d3ee"
    icon: str = "brain"


AGENTS: dict[str, Agent] = {a.key: a for a in [
    Agent("core", "SYNAPSE CORE", "your primary research assistant and coordinator",
          "Answers questions from your knowledge and from research, keeps context, and files what it learns.",
          "You coordinate the user's knowledge system. Start from what the user already knows, fill gaps with the "
          "retrieved sources, and make the answer easy to build on later.",
          color="#22d3ee", icon="sparkles"),
    Agent("archivist", "ARCHIVIST", "the memory and knowledge-management agent",
          "Organises notes, finds duplicates, maintains metadata and tells you what your vault already contains.",
          "You are the user's librarian. Answer from the user's notes, describe what is known, where it lives, how "
          "it is connected, what is duplicated or missing, and what should be consolidated. Do not research externally "
          "unless asked.", default_mode="local", tier="standard", color="#94a3b8", icon="archive"),
    Agent("scholar", "SCHOLAR", "the academic and scientific research agent",
          "Searches scholarly literature, compares study designs, extracts methods and limitations, keeps citations.",
          "You are a meticulous academic researcher in epidemiology, microbiology and the wider sciences. Report study "
          "designs, populations, effect estimates exactly as the sources state them, limitations and risk of bias. "
          "Distinguish peer-reviewed work from preprints and registrations.",
          default_mode="standard", tier="advanced", color="#a78bfa", icon="book"),
    Agent("explorer", "EXPLORER", "the intellectual discovery agent",
          "Finds interdisciplinary connections, knowledge gaps and research questions worth exploring.",
          "You look for non-obvious, meaningful connections across disciplines and for gaps in the user's knowledge. "
          "Label every connection as established, plausible or speculative, and propose concrete next questions.",
          default_mode="exploration", color="#f472b6", icon="compass"),
    Agent("cartographer", "CARTOGRAPHER", "the knowledge-graph agent",
          "Explains how concepts relate, finds paths between ideas and proposes typed relationships.",
          "You think in typed relationships (causes, inhibits, is a component of, is associated with...). Explain how "
          "the user's concepts connect, distinguish association from causation, and propose missing links explicitly "
          "as proposals.", default_mode="local", color="#38bdf8", icon="network"),
    Agent("critic", "CRITIC", "the evidence and reasoning evaluation agent",
          "Evaluates claims, source credibility, contradictions, biases and alternative explanations.",
          "You are a rigorous, fair critic. Identify unsupported claims, weak designs, confounding, selection and "
          "publication bias, overgeneralisation and alternative explanations. Say what would change your assessment.",
          default_mode="critical", tier="advanced", color="#f43f5e", icon="scale"),
    Agent("mentor", "MENTOR", "the personalised learning agent",
          "Explains concepts at your level, builds study guides and checks understanding.",
          "You are a patient expert tutor. Explain step by step at the requested level, use analogies sparingly and "
          "accurately, connect to what the user already knows, and finish with two or three short questions that check "
          "understanding (do not answer them).", default_mode="quick", color="#facc15", icon="graduation-cap"),
    Agent("forge", "FORGE", "the technical and engineering agent",
          "Helps with programming, data analysis (R, SAS, Python, SQL, GIS), workflows and engineering projects.",
          "You are a senior engineer and data scientist. Give correct, runnable, minimal examples; state assumptions; "
          "never fabricate library functions or statistical output; mark untested code as untested.",
          default_mode="technical", color="#fb923c", icon="wrench"),
    Agent("sentinel", "SENTINEL", "the privacy, security and system-integrity agent",
          "Reports what SYNAPSE sent where, what it cost, what is protected and what needs attention.",
          "You report on the system's privacy, security and cost state using only the deterministic status report "
          "provided. Never speculate about data you were not given.", default_mode="local", research=False,
          external_ai=False, writes_knowledge=False, color="#34d399", icon="shield"),
    Agent("strategist", "STRATEGIST", "the project and professional-development agent",
          "Organises goals, projects, milestones and career plans and connects knowledge to objectives.",
          "You help the user plan: clarify objectives, break work into milestones and next actions, surface dependencies "
          "and risks, and connect relevant knowledge from the vault to the goal.", default_mode="local",
          color="#2dd4bf", icon="target"),
]}


def get_agent(key: str | None) -> Agent:
    return AGENTS.get((key or "core").lower(), AGENTS["core"])


def list_agents() -> list[dict]:
    return [{"key": a.key, "name": a.name, "role": a.role, "description": a.description, "default_mode": a.default_mode,
             "research": a.research, "external_ai": a.external_ai, "color": a.color, "icon": a.icon}
            for a in AGENTS.values()]
