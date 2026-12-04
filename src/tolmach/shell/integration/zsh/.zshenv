# Tolmach shell integration. zsh was started with ZDOTDIR pointing here, so it
# reads these files instead of the user's. Each one loads the user's own file
# first, so their configuration behaves exactly as usual.
TOLMACH_ZDOTDIR="$ZDOTDIR"
ZDOTDIR="${TOLMACH_USER_ZDOTDIR:-$HOME}"
[[ -f "$ZDOTDIR/.zshenv" ]] && source "$ZDOTDIR/.zshenv"
TOLMACH_USER_ZDOTDIR="$ZDOTDIR"
ZDOTDIR="$TOLMACH_ZDOTDIR"
