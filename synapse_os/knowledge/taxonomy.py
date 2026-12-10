"""Hierarchical knowledge-domain taxonomy used for multi-label classification.

Domains are identified by slugs. Each belongs to a group (shown as a "galaxy" in the graph's
Universe mode and as a nested Obsidian tag ``domain/<group>/<domain>``). The keyword lexicons give a
deterministic, model-free classifier; local or Claude models refine it when available.

New domains are added at runtime when they become genuinely useful (see ``classifier.py``); user
additions are stored in ``99 - System/Domains.md`` so they survive rebuilds.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Group:
    key: str
    label: str
    color: str


@dataclass
class Domain:
    key: str
    label: str
    group: str
    keywords: tuple[str, ...]
    parent: str | None = None
    custom: bool = False
    extra: dict = field(default_factory=dict)


# Discipline colours are a validated categorical palette for dark surfaces, assigned in this fixed order (one slot per
# group, never cycled): every adjacent pair stays distinguishable under protanopia and deuteranopia (CVD ΔE ≥ 10 in
# OKLab ×100), with ≥ 3:1 contrast on the interface's card and graph backgrounds. Colour is never the only cue:
# labels, legends and filters name the disciplines too. "Uncategorized" is a neutral grey, not a ninth hue.
GROUPS = {
    g.key: g
    for g in [
        Group("life-sciences", "Life Sciences", "#338ced"),
        Group("medicine-public-health", "Medicine & Public Health", "#e76624"),
        Group("physical-sciences", "Physical Sciences", "#00a888"),
        Group("formal-sciences", "Mathematics, Statistics & Methods", "#d28e05"),
        Group("technology-engineering", "Technology & Engineering", "#e24d8b"),
        Group("humanities-social", "Humanities & Social Sciences", "#0aac23"),
        Group("personal-professional", "Personal & Professional", "#9887ef"),
        Group("interests", "Entertainment & Interests", "#eb6263"),
        Group("uncategorized", "Uncategorized", "#7c8aa0"),
    ]
}


def _d(key, label, group, keywords, parent=None):
    return Domain(key, label, group, tuple(k.lower() for k in keywords), parent)


_DOMAINS = [
    # ------------------------------------------------------------------ life sciences
    _d("biology", "Biology", "life-sciences", ["biology", "biological", "organism", "cell", "cellular", "species", "tissue", "physiology of", "life cycle"]),
    _d("microbiology", "Microbiology", "life-sciences", ["microbiology", "microbe", "microbial", "microorganism", "microbiome", "culture medium", "colony", "biofilm", "pathogen", "pathogenic", "commensal", "quorum sensing", "gram-negative", "gram-positive", "host-pathogen"], "biology"),
    _d("virology", "Virology", "life-sciences", ["virus", "viral", "virology", "virion", "viremia", "viraemia", "serotype", "flavivirus", "dengue", "denv", "zika", "influenza", "coronavirus", "sars-cov-2", "hiv", "retrovirus", "capsid", "envelope protein", "replication cycle", "viral load", "arbovirus", "hepatitis", "measles", "ebola", "rsv", "norovirus", "rotavirus", "west nile", "chikungunya", "yellow fever"], "microbiology"),
    _d("bacteriology", "Bacteriology", "life-sciences", ["bacteria", "bacterial", "bacterium", "bacteriology", "staphylococcus", "streptococcus", "escherichia", "e. coli", "salmonella", "mycobacterium", "tuberculosis", "clostridioides", "c. difficile", "pseudomonas", "klebsiella", "antibiotic resistance", "antimicrobial resistance", "amr", "mrsa", "vre", "carbapenem", "beta-lactamase", "wolbachia", "endosymbiont"], "microbiology"),
    _d("parasitology", "Parasitology", "life-sciences", ["parasite", "parasitic", "parasitology", "plasmodium", "malaria", "helminth", "protozoa", "protozoan", "trypanosoma", "leishmania", "schistosoma", "toxoplasma", "giardia", "cryptosporidium", "nematode", "tick", "mosquito"], "microbiology"),
    _d("mycology", "Mycology", "life-sciences", ["fungus", "fungi", "fungal", "mycology", "candida", "aspergillus", "cryptococcus", "yeast", "mold", "mould", "candida auris"], "microbiology"),
    _d("immunology", "Immunology", "life-sciences", ["immune", "immunity", "immunology", "antibody", "antibodies", "antigen", "t cell", "t-cell", "b cell", "b-cell", "cytokine", "interferon", "innate immunity", "adaptive immunity", "neutralizing", "neutralising", "fc receptor", "fcγ", "fc gamma", "macrophage", "dendritic cell", "inflammation", "inflammatory", "complement system", "antibody-dependent enhancement", "ade", "immunopathology", "immunogenicity", "seroconversion", "igg", "igm", "lymphocyte", "mhc"]),
    _d("genetics", "Genetics", "life-sciences", ["gene", "genes", "genetic", "genetics", "genome", "genomic", "allele", "mutation", "heritability", "polymorphism", "snp", "chromosome", "sequencing", "phylogenetic", "phylogeny", "genotype", "phenotype", "crispr"]),
    _d("molecular-biology", "Molecular Biology", "life-sciences", ["molecular", "protein", "proteins", "dna", "rna", "mrna", "transcription", "translation", "enzyme", "enzymes", "pcr", "rt-pcr", "plasmid", "receptor binding", "signaling pathway", "signalling pathway", "protein folding", "dna repair", "gene expression"]),
    _d("ecology", "Ecology", "life-sciences", ["ecology", "ecological", "ecosystem", "population dynamics", "predator", "prey", "biodiversity", "habitat", "niche", "carrying capacity", "lotka-volterra", "species interaction", "vector ecology", "climate change", "environmental change"]),
    _d("evolution", "Evolution", "life-sciences", ["evolution", "evolutionary", "natural selection", "adaptation", "fitness", "speciation", "selective pressure", "darwin", "coevolution", "virulence evolution", "horizontal gene transfer"]),
    _d("astrobiology", "Astrobiology", "life-sciences", ["astrobiology", "extremophile", "extremophiles", "habitability", "habitable zone", "biosignature", "origin of life", "abiogenesis", "panspermia", "europa", "enceladus", "mars", "martian", "exoplanet", "radiation resistance", "deinococcus", "tardigrade", "planetary protection", "life on other planets", "extraterrestrial"]),
    # ------------------------------------------------------------------ medicine & public health
    _d("epidemiology", "Epidemiology", "medicine-public-health", ["epidemiology", "epidemiological", "epidemiologic", "incidence", "prevalence", "outbreak", "epidemic", "pandemic", "endemic", "transmission", "attack rate", "case fatality", "basic reproduction number", "r0", "reproduction number", "cohort study", "case-control", "cross-sectional", "relative risk", "odds ratio", "hazard ratio", "confounding", "bias", "surveillance", "seroprevalence", "contact tracing", "herd immunity", "exposure", "risk factor", "incubation period", "serial interval", "sir model", "compartmental model"]),
    _d("infectious-diseases", "Infectious Diseases", "medicine-public-health", ["infectious disease", "infection", "infections", "infected", "infectious", "communicable", "sepsis", "antimicrobial", "antiviral", "zoonosis", "zoonotic", "vector-borne", "nosocomial", "emerging infectious", "neglected tropical", "severe dengue", "dengue hemorrhagic fever", "dengue shock syndrome", "febrile illness"], "epidemiology"),
    _d("infection-prevention", "Infection Prevention & Control", "medicine-public-health", ["infection prevention", "infection control", "ipc", "hand hygiene", "healthcare-associated infection", "hai", "hospital-acquired", "isolation precautions", "personal protective equipment", "ppe", "sterilization", "disinfection", "environmental cleaning", "central line", "clabsi", "cauti", "surgical site infection", "antimicrobial stewardship", "cdc nhsn", "standard precautions", "transmission-based precautions"]),
    _d("clinical-medicine", "Clinical Medicine", "medicine-public-health", ["clinical", "patient", "patients", "diagnosis", "diagnostic", "treatment", "therapy", "symptom", "symptoms", "prognosis", "hospital", "hospitalization", "mortality", "morbidity", "clinical trial", "randomized controlled trial", "comorbidity", "icu"]),
    _d("physiology", "Physiology", "medicine-public-health", ["physiology", "physiological", "homeostasis", "cardiovascular", "respiratory", "renal", "endocrine", "metabolism", "vascular permeability", "plasma leakage", "organ function"]),
    _d("pharmacology", "Pharmacology", "medicine-public-health", ["pharmacology", "drug", "drugs", "dose", "dosing", "pharmacokinetics", "pharmacodynamics", "adverse event", "side effect", "medication", "antiviral drug", "antibiotic", "inhibitor"]),
    _d("vaccines", "Vaccines & Vaccinology", "medicine-public-health", ["vaccine", "vaccines", "vaccination", "vaccinated", "immunization", "immunisation", "vaccinology", "dengvaxia", "qdenga", "tak-003", "cyd-tdv", "booster", "efficacy", "vaccine efficacy", "vaccine effectiveness", "adjuvant", "live-attenuated", "mrna vaccine", "inactivated vaccine", "seroprotection", "correlate of protection", "vaccine hesitancy"]),
    _d("biostatistics", "Biostatistics", "medicine-public-health", ["biostatistics", "statistical", "regression", "logistic regression", "cox model", "survival analysis", "confidence interval", "p-value", "p value", "hypothesis test", "sample size", "power analysis", "bayesian", "likelihood", "meta-analysis", "heterogeneity", "sensitivity", "specificity", "roc curve", "multivariable", "mixed model", "propensity score"], "epidemiology"),
    _d("emergency-management", "Emergency Management & Preparedness", "medicine-public-health", ["emergency management", "emergency preparedness", "preparedness", "disaster", "incident command", "ics", "mass casualty", "surge capacity", "bioterrorism", "response plan", "continuity of operations", "hazard vulnerability", "public health emergency"]),
    _d("environmental-health", "Environmental Health", "medicine-public-health", ["environmental health", "air pollution", "water quality", "sanitation", "wash", "exposure assessment", "toxicology", "heat wave", "climate and health", "one health", "vector control"]),
    _d("global-health", "Global Health", "medicine-public-health", ["global health", "low- and middle-income", "lmic", "who", "world health organization", "tropical", "health systems", "universal health coverage", "humanitarian"]),
    _d("public-health-policy", "Public Health Policy", "medicine-public-health", ["public health policy", "health policy", "regulation", "mandate", "health equity", "social determinants", "public health law", "intervention policy", "guidance", "recommendation"]),
    # ------------------------------------------------------------------ formal sciences & methods
    _d("mathematics", "Mathematics", "formal-sciences", ["mathematics", "mathematical", "theorem", "proof", "algebra", "calculus", "differential equation", "linear algebra", "topology", "probability", "graph theory", "number theory", "matrix"]),
    _d("statistics", "Statistics", "formal-sciences", ["statistics", "statistical inference", "estimator", "variance", "distribution", "sampling", "bootstrap", "time series", "causal inference", "directed acyclic graph", "dag"]),
    _d("mathematical-modeling", "Mathematical Modeling", "formal-sciences", ["mathematical model", "mathematical modeling", "mathematical modelling", "simulation", "agent-based model", "compartmental", "sir", "seir", "differential equations", "dynamical system", "transmission model", "stochastic model", "parameter estimation"]),
    _d("research-methods", "Research Methods", "formal-sciences", ["research methods", "methodology", "study design", "research design", "systematic review", "protocol", "data collection", "validity", "reliability", "qualitative research", "mixed methods", "preregistration", "reproducibility"]),
    _d("scientific-writing", "Scientific Writing", "formal-sciences", ["scientific writing", "manuscript", "peer review", "abstract writing", "citation", "journal submission", "grant writing", "literature review", "thesis", "dissertation"]),
    _d("data-science", "Data Science", "formal-sciences", ["data science", "data analysis", "data visualization", "dataset", "pandas", "dataframe", "machine learning model", "feature engineering", "dashboard", "r programming", "tidyverse", "sas", "sql query"]),
    # ------------------------------------------------------------------ physical sciences
    _d("chemistry", "Chemistry", "physical-sciences", ["chemistry", "chemical", "molecule", "reaction", "compound", "organic chemistry", "catalyst", "bond", "ph", "oxidation", "spectroscopy"]),
    _d("physics", "Physics", "physical-sciences", ["physics", "quantum", "relativity", "particle", "thermodynamics", "electromagnetism", "mechanics", "energy level", "photon", "entropy"]),
    _d("astronomy", "Astronomy", "physical-sciences", ["astronomy", "astronomical", "star", "stars", "galaxy", "galaxies", "telescope", "planet", "planets", "solar system", "nebula", "supernova", "jwst", "orbit"]),
    _d("cosmology", "Cosmology", "physical-sciences", ["cosmology", "big bang", "dark matter", "dark energy", "cosmic microwave background", "inflation theory", "universe expansion", "hubble constant"], "astronomy"),
    _d("geology", "Geology", "physical-sciences", ["geology", "geological", "rock", "mineral", "plate tectonics", "volcano", "earthquake", "sediment", "stratigraphy"]),
    _d("planetary-science", "Planetary Science", "physical-sciences", ["planetary science", "mars", "europa", "enceladus", "titan", "venus", "planetary atmosphere", "subsurface ocean", "regolith", "moons"], "astronomy"),
    _d("materials-science", "Materials Science", "physical-sciences", ["materials science", "polymer", "alloy", "crystal", "composite", "semiconductor", "tensile strength", "nanomaterial"]),
    # ------------------------------------------------------------------ technology & engineering
    _d("computer-science", "Computer Science", "technology-engineering", ["computer science", "algorithm", "algorithms", "data structure", "complexity", "computation", "programming language", "compiler", "operating system", "database"]),
    _d("artificial-intelligence", "Artificial Intelligence", "technology-engineering", ["artificial intelligence", "machine learning", "deep learning", "neural network", "large language model", "llm", "transformer", "embedding", "reinforcement learning", "claude", "gpt", "retrieval-augmented", "rag"], "computer-science"),
    _d("cybersecurity", "Cybersecurity", "technology-engineering", ["cybersecurity", "security", "encryption", "vulnerability", "malware", "phishing", "authentication", "prompt injection", "threat model", "zero trust", "firewall", "exploit"], "computer-science"),
    _d("software-engineering", "Software Engineering", "technology-engineering", ["software engineering", "software", "python", "typescript", "javascript", "api", "git", "testing", "refactoring", "architecture", "code review", "deployment", "react", "fastapi"], "computer-science"),
    _d("gis", "Geographic Information Systems", "technology-engineering", ["gis", "geographic information system", "spatial analysis", "geospatial", "arcgis", "qgis", "shapefile", "raster", "geocoding", "spatial epidemiology", "hotspot analysis", "kriging", "choropleth", "remote sensing", "spatial autocorrelation", "moran's i"]),
    _d("mechanical-engineering", "Mechanical Engineering", "technology-engineering", ["mechanical engineering", "mechanism", "gear", "torque", "stress analysis", "cad", "tolerance", "fastener", "load bearing"]),
    _d("electrical-engineering", "Electrical Engineering", "technology-engineering", ["electrical engineering", "circuit", "voltage", "current", "resistor", "microcontroller", "arduino", "pcb", "signal processing"]),
    _d("energy", "Energy", "technology-engineering", ["energy", "solar power", "wind power", "battery", "grid", "renewable", "fossil fuel", "power plant"]),
    _d("nuclear-science", "Nuclear Science", "technology-engineering", ["nuclear", "fission", "fusion", "reactor", "radiation", "isotope", "radioactive", "half-life", "ionizing radiation"]),
    _d("robotics", "Robotics", "technology-engineering", ["robot", "robotics", "actuator", "servo", "autonomous", "kinematics", "ros"]),
    _d("aerospace", "Aerospace", "technology-engineering", ["aerospace", "rocket", "spacecraft", "satellite", "aerodynamics", "propulsion", "orbital mechanics", "nasa", "launch vehicle"]),
    _d("3d-printing", "3D Printing", "technology-engineering", ["3d printing", "3d-printing", "3d printer", "additive manufacturing", "fdm", "sla", "filament", "pla", "petg", "slicer", "infill", "stl file", "print bed", "nozzle", "layer height"]),
    # ------------------------------------------------------------------ humanities & social sciences
    _d("history", "History", "humanities-social", ["history", "historical", "century", "ancient", "medieval", "war", "empire", "revolution", "era", "historian"]),
    _d("history-of-science", "History of Science & Medicine", "humanities-social", ["history of science", "history of medicine", "discovered by", "pasteur", "koch", "jenner", "snow's", "fleming", "darwin's"], "history"),
    _d("philosophy", "Philosophy", "humanities-social", ["philosophy", "philosophical", "epistemology", "metaphysics", "ontology", "logic", "consciousness", "free will", "phenomenology", "philosophy of science"]),
    _d("psychology", "Psychology", "humanities-social", ["psychology", "psychological", "cognitive", "behavior", "behaviour", "memory", "emotion", "motivation", "perception", "mental health"]),
    _d("sociology", "Sociology", "humanities-social", ["sociology", "social", "society", "inequality", "community", "institution", "social network"]),
    _d("anthropology", "Anthropology", "humanities-social", ["anthropology", "culture", "cultural", "ethnography", "kinship", "ritual"]),
    _d("political-science", "Political Science", "humanities-social", ["political", "politics", "government", "democracy", "election", "policy making", "geopolitics", "governance"]),
    _d("economics", "Economics", "humanities-social", ["economics", "economic", "market", "inflation", "gdp", "cost-effectiveness", "health economics", "supply and demand", "incentive"]),
    _d("ethics", "Ethics", "humanities-social", ["ethics", "ethical", "moral", "bioethics", "informed consent", "justice", "autonomy", "beneficence", "research ethics", "irb"]),
    _d("religion", "Religion", "humanities-social", ["religion", "religious", "theology", "faith", "church", "scripture", "spiritual"]),
    _d("linguistics", "Linguistics", "humanities-social", ["linguistics", "language", "grammar", "syntax", "semantics", "phonology", "etymology"]),
    # ------------------------------------------------------------------ personal & professional
    _d("education", "Education", "personal-professional", ["education", "course", "lecture", "exam", "study", "studying", "learning", "curriculum", "homework", "assignment", "syllabus", "university", "graduate school"]),
    _d("career-development", "Career Development", "personal-professional", ["career", "job", "resume", "cv", "interview", "networking", "internship", "promotion", "certification", "cic", "professional development"]),
    _d("professional-skills", "Professional Skills", "personal-professional", ["communication", "presentation", "leadership", "management", "negotiation", "teamwork", "public speaking"]),
    _d("personal-finance", "Personal Finance", "personal-professional", ["budget", "savings", "investment", "retirement", "loan", "credit score", "personal finance", "taxes"]),
    _d("personal-projects", "Personal Projects", "personal-professional", ["personal project", "side project", "my project", "build", "diy"]),
    _d("productivity", "Productivity", "personal-professional", ["productivity", "time management", "habit", "workflow", "focus", "note-taking", "second brain", "obsidian", "zettelkasten"]),
    _d("goals", "Goals", "personal-professional", ["goal", "goals", "objective", "milestone", "plan", "resolution", "ambition"]),
    _d("creative-ideas", "Creative Ideas", "personal-professional", ["idea", "ideas", "brainstorm", "creative", "concept art", "invention"]),
    # ------------------------------------------------------------------ interests
    _d("literature", "Literature", "interests", ["literature", "novel", "poem", "poetry", "author", "book", "fiction", "literary"]),
    _d("science-fiction", "Science Fiction", "interests", ["science fiction", "sci-fi", "scifi", "dystopia", "space opera", "cyberpunk", "asimov", "dune"], "literature"),
    _d("gaming", "Gaming", "interests", ["game", "gaming", "video game", "board game", "rpg", "strategy game", "esports"]),
    _d("magic-the-gathering", "Magic: The Gathering", "interests", ["magic: the gathering", "mtg", "commander", "edh", "mana", "planeswalker", "deck", "decks", "sideboard", "sleeves", "deck box", "card draw", "mana curve", "precon"], "gaming"),
    _d("worldbuilding", "Worldbuilding", "interests", ["worldbuilding", "world-building", "fictional world", "lore", "magic system", "fantasy map", "faction", "campaign setting"]),
    _d("technology", "Technology (consumer)", "interests", ["gadget", "smartphone", "iphone", "laptop", "pc build", "home lab", "homelab", "consumer tech"]),
    _d("vehicles", "Vehicles", "interests", ["car", "cars", "vehicle", "engine", "motorcycle", "electric vehicle", "ev", "horsepower", "transmission fluid"]),
    _d("hobbies", "Hobbies", "interests", ["hobby", "hobbies", "craft", "collecting", "hiking", "cooking", "photography", "gardening"]),
]

DOMAINS: dict[str, Domain] = {d.key: d for d in _DOMAINS}


def domain_label(key: str | None) -> str:
    if not key:
        return "Uncategorized"
    dom = DOMAINS.get(key)
    return dom.label if dom else key.replace("-", " ").title()


def domain_group(key: str | None) -> str:
    dom = DOMAINS.get(key or "")
    return dom.group if dom else "uncategorized"


def domain_color(key: str | None) -> str:
    return GROUPS[domain_group(key)].color


def domain_tag(key: str | None) -> str | None:
    """Nested Obsidian tag used for graph colour groups (``domain/life-sciences/virology``)."""
    if not key:
        return None
    return f"domain/{domain_group(key)}/{key}"


def register_custom_domain(key: str, label: str, group: str = "uncategorized", keywords: list[str] | None = None,
                           parent: str | None = None) -> Domain:
    dom = Domain(key, label, group if group in GROUPS else "uncategorized",
                 tuple(k.lower() for k in (keywords or [label])), parent, custom=True)
    DOMAINS[key] = dom
    return dom


def taxonomy_tree() -> list[dict]:
    tree = []
    for group in GROUPS.values():
        children = [d for d in DOMAINS.values() if d.group == group.key]
        if not children and group.key != "uncategorized":
            continue
        tree.append({
            "key": group.key,
            "label": group.label,
            "color": group.color,
            "domains": [
                {"key": d.key, "label": d.label, "parent": d.parent, "custom": d.custom}
                for d in sorted(children, key=lambda x: x.label)
            ],
        })
    return tree
