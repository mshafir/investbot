"""investbot. Importing the package loads `.env` into the environment.

Done here, at the root, because several modules compute defaults from
os.environ at import time (data paths, the EDGAR contact address) and a
`load_dotenv()` call anywhere later runs after they have already looked.
pydantic-settings reads `.env` too, but only into its own Settings object.

A value already in the environment is never overridden: a shell export for
one run beats the file.
"""
from dotenv import load_dotenv

load_dotenv(override=False)
