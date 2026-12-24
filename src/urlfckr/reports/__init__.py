"""Report generation."""

from urlfckr.reports.interactive import build_html
from urlfckr.reports.text import (
    build_document_report,
    build_secret_report,
    build_url_report,
    save_results,
)

__all__ = ["build_document_report", "build_html", "build_secret_report", "build_url_report", "save_results"]
