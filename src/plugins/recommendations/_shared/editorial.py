"""Editorial task text shared by discovery, ranking and reading."""

from assistant.runtime.agent_context import load_instructions

QUALITY_POLICY = load_instructions("recommendation-quality") + "\nKeep ranking system, year and category explicit; JCR Q1 and CAS Zone 1 are distinct. SCI indexing alone is not a quartile. Use verified publication status; a workshop or submission does not inherit main-conference rank. Never infer misconduct from missing detail or scores alone."

POOL_LANGUAGE = load_instructions("pool-language") + "\nPreserve exact original title in title and concise Chinese display_title. Write summary, topics, discovery_reason and quality commentary in Simplified Chinese. Preserve identifiers, bibliographic names, links and acronyms. Translation adds no research facts."
