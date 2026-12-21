"""Modular tool registry enforcing Shield sink classes and Brake risk tiers."""

from .registry import ToolSpec, ToolRegistry, REGISTRY, register_tool

__all__ = ["REGISTRY", "ToolRegistry", "ToolSpec", "register_tool"]
