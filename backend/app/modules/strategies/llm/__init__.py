"""LLM thesis pipeline for LlmEventStrategy (pivot plan §P.C session 2).

  - `prompts.py`  : versioned cached system prompts (≥ 1024 chars so the
                    AnthropicClient's cache breakpoint engages)
  - `parser.py`   : strict pydantic JSON-mode response parser
"""
