"""Shared persistence infrastructure for MK Data Centre."""
from data_centre.storage.database import DataCentreDatabase, default_data_centre_path
__all__ = ["DataCentreDatabase", "default_data_centre_path"]
