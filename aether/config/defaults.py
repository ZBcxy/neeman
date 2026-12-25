DEFAULT_SETTINGS = {
    "app": {
        "name": "Aether Agent",
        "version": "0.1.0",
        "environment": "development",
    },
    "model": {
        "provider": "openai",
        "model": "gpt-4o",
        "temperature": 0.7,
        "max_tokens": 4096,
        "timeout": 60,
        "base_url": None,
    },
    "runtime": {
        "max_tool_rounds": 8,
        "stream": True,
    },
    "security": {
        "default_tool_permission": "require_approval",
        "approval_required_tools": [],
    },
    "storage": {
        "database": "data/aether.db",
    },
}