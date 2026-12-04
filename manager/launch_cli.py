"""PyInstaller entry point of mbusb-cli.exe."""
import sys

from mbusb_manager.cli import main

sys.exit(main())
