from neeman import __version__

DEFAULT_SETTINGS = {
    "app": {
        "name": "NE'EMAN",
        "version": __version__,
        "environment": "development",
    },
    "model": {
        "protocol": "openai-compatible",
        "model": "gpt-4o",
        "temperature": 0.7,
        "max_tokens": 4096,
        "timeout": 60,
        "base_url": None,
    },
    "runtime": {
        "max_tool_rounds": 8,
        "stream": True,
        "planning_enabled": True,
        "max_plan_steps": 12,
        "max_replans": 2,
        "max_step_attempts": 2,
        "max_parallel_plan_steps": 1,
        "max_plan_step_duration_seconds": 300.0,
    },
    "security": {
        "default_tool_permission": "require_approval",
        "approval_required_tools": [],
    },
    "storage": {
        "database": "data/neeman.db",
    },
}
