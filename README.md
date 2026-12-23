# SentinelAI

SentinelAI is a policy-aware security testing and assurance framework for tool-using AI agents. It runs attack and benign scenarios against a synthetic company-assistant agent backed by a local Ollama model, seven tools, and SQLite, logs every tool call through a single choke point (`execute_tool`), and issues deterministic code-only verdicts without an LLM judge. Four defence versions (V1 none, V2 prompt-only, V3 tool-layer enforcement, V4 enforcement plus scripted approval) are compared under identical scenarios, data, and model settings.

## Reproduce
