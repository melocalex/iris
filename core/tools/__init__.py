"""Modular tool registry enforcing Shield sink classes and Brake risk tiers."""

from .builtin import describe_tools, register_builtin_tools
from .github_tools import register_github_tools
from .registry import REGISTRY, ToolRegistry, ToolSpec, register_tool

__all__ = [
    "REGISTRY",
    "ToolRegistry",
    "ToolSpec",
    "describe_tools",
    "register_builtin_tools",
    "register_github_tools",
    "register_tool",
]
