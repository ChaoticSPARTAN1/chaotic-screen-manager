# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
import sys

if len(sys.argv) > 1 and sys.argv[1] == "steam-shortcut":
    from .steam_shortcut import main
    raise SystemExit(main(sys.argv[2:]))
from .hub import main

raise SystemExit(main())
