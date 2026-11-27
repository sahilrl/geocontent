"""
scripts/_bootstrap.py: Django setup for exploration scripts.
"""

import os
import sys
from pathlib import Path

import django

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# `python scripts/xx.py` puts scripts/ on sys.path, NOT the project root
# without this, `import config` / `import apps` fails.
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()
