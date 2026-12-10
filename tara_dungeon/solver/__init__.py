"""Evaluator-only scenario solver. Never expose reports to the playing agent."""

from tara_dungeon.solver.service import solve, verify
from tara_dungeon.solver.models import Limits, Report

__all__ = ["Limits", "Report", "solve", "verify"]
