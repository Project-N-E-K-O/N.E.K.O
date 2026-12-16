import { ensureAppShellRegistry } from '../runtime-registry';

// Lightweight subpage bundle for the 6 avatar subpage templates that only need
// the 12 base avatar-ui-buttons slices without pulling in the full pet-shell.
// Top-level evaluation MUST stay strictly side-effect-free.
ensureAppShellRegistry();
