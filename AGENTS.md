# Top Chef project routing

This repository is the FastAPI system and its bundled admin/cashier UI. The sibling `../menu` repository is the public customer site. For work that may affect either side, read [the project skill](.agents/skills/top-chef-system/SKILL.md) and only the reference it routes to. Check the other repository's current state before changing a shared API contract.

The project skill is a source map, not proof that deployed code, remote schema, or live configuration matches this checkout. Verify those boundaries for the task at hand. Preserve unrelated changes and avoid reading or printing `.env` during discovery.

## Frontend UI & Motion Standard

All new frontend screens under `frontend/` must use smooth, refined, fluid animations built on the shared motion primitives (`frontend/src/components/ui/Motion.tsx` with `motion`):
- Apply staggered entrances for page sections/cards/lists, `AnimatePresence` transitions for state, error, modal, drawer, and toast changes, and tactile hover/press micro-interactions on interactive controls.
- Keep motion fast and purposeful (150–400ms, smooth ease-out or snappy spring physics) and GPU-composited (`transform` and `opacity` only — avoid animating layout properties).
- Always respect `prefers-reduced-motion` via `<MotionConfig reducedMotion="user">` at the app root and matching CSS media queries.
