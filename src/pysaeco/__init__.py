"""Python library for Saeco-family coffee machines."""

from pysaeco.avanti import MachineStatus
from pysaeco.client import SaecoClient, scan

__all__ = ["MachineStatus", "SaecoClient", "scan"]
