import sys

from .server import main

if __name__ == "__main__":
    if sys.argv[1:] == ["seed"]:
        from .db import seed
        print(f"written {seed()}")
    else:
        main()
