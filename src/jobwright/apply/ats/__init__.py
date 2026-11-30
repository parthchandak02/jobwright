"""ATS (applicant tracking system) detection from an application URL."""

from jobwright.apply.ats.detect import ats_family, detect_ats

__all__ = ["ats_family", "detect_ats"]
