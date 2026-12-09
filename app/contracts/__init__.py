"""Frozen interfaces shared by every lane: events, llm, tools, api (plus common primitives).

Contracts are Pydantic models, enums, Protocols and typed exceptions only. No business logic.
Frozen after Phase 0 (tag ``p0-contracts``). Change only through the contract change process
in CLAUDE.md: a request in a lane handoff, then one commit on the main line.
"""

CONTRACT_VERSION = "1.0.0"
