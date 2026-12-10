# GENESIS curricula

One YAML file per discipline. They are outlines of what to learn, written by SYNAPSE's developers from standard
syllabi; they are not knowledge and not evidence. SYNAPSE measures how much of each outline your vault covers and
plans learning tasks from them. Research tasks then find, cite and check the actual sources.

Fields of a file:

- `id`, `title`, `summary`, `aliases` (other names for the whole discipline, such as "public health"; a
  sub-topic belongs in a unit's `area` or `topics`, so "learn biochemistry" selects only biochemistry), `domains`
  (taxonomy keys of `synapse_os/knowledge/taxonomy.py`).
- `references`: open textbooks and courses suggested for the discipline. Titles and publishers as published;
  SYNAPSE has not checked them and stores no links to them.
- `units`: each has an `id` (unique across all files), `title`, `level` (`introductory`, `undergraduate`,
  `advanced-undergraduate`, `graduate`, `research`), `area` (a sub-discipline), `concepts`, optional
  `topics` (other names that select the unit, such as "disease transmission"), `equations`, `terms`, `open`
  (recognized open questions) and `requires` (unit ids, from any discipline, that should come first).

A request names a topic, and SYNAPSE picks the units in this order: a track of a combined file
("astrobiology"), a discipline's id or title, an area, a unit's `topics`, a discipline alias, a unit title, and
last the units that teach a concept of that name.

A concept is written `Name|alias|alias`: the name is the title SYNAPSE looks for in the vault, and the aliases
are other titles that count as the same concept.

`links.yaml` holds cross-disciplinary links between concepts. They are structural or topical
(`prerequisite_for`, `application_of`, `analogous_to`), never causal.
