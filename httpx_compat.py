"""Use standard httpx, with httpx2 for preconfigured legacy workspaces."""

try:
    import httpx
except ImportError:
    import httpx2 as httpx
