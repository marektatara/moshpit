"""Project types for the new-project wizard. Kept in one place; ids match the Discovery question bank."""

PROJECT_TYPES: list[dict[str, str]] = [
    {"id": "generic", "name": "General software", "description": "A normal application or service with no special risk."},
    {"id": "ai", "name": "AI or machine learning", "description": "Trained models, data pipelines, evaluation."},
    {"id": "llm", "name": "LLM application", "description": "Prompts, agents or retrieval on top of a language model."},
    {"id": "integration", "name": "Integration", "description": "Connects existing systems, APIs or data sources."},
    {"id": "mobile", "name": "Mobile app", "description": "An iOS or Android app with its backend."},
    {"id": "small", "name": "Small tool", "description": "A small script, internal tool or prototype."},
]

PROJECT_TYPE_IDS = [t["id"] for t in PROJECT_TYPES]
