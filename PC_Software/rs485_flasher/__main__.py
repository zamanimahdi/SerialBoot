"""Entry point of ``python -m rs485_flasher``.

Without arguments the graphical user interface starts; with arguments the
program works as a command line tool (see ``python -m rs485_flasher --help``).
"""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
