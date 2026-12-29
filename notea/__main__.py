# -*- coding: utf-8 -*-
"""支持 `python3 -m notea` 调用。"""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
