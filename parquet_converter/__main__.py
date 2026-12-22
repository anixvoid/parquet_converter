"""Allow ``python -m parquet_converter`` to start the GUI."""

from .app import main

if __name__ == "__main__":
    raise SystemExit(main())
