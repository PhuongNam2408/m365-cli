import sys

# Absolute import: PyInstaller runs this file as a plain script, where a relative import has no parent package.
from m365_cli.main import main

if __name__ == "__main__":
    sys.exit(main())
