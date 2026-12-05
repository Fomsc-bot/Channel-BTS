"""Autonomous agents for BTS Spotlight YouTube automation."""

__all__ = [
    "PrePublishAgent",
    "PerformanceAgent",
]


def __getattr__(name: str):
    if name == "PrePublishAgent":
        from src.agents.pre_publish_agent import PrePublishAgent
        return PrePublishAgent
    if name == "PerformanceAgent":
        from src.agents.performance_agent import PerformanceAgent
        return PerformanceAgent
    raise AttributeError(name)
