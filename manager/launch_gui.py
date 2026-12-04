"""PyInstaller entry point of MultiBootUSB.exe."""
import sys

from mbusb_manager.gui.app import main

sys.exit(main())
