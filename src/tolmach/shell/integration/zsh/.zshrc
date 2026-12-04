# From here on ZDOTDIR is the user's again, so their .zlogin and any nested zsh
# behave normally.
ZDOTDIR="$TOLMACH_USER_ZDOTDIR"
# macOS /etc/zshrc ran while ZDOTDIR still pointed at this folder and set
# HISTFILE to a file here. Put history back where the user's zsh keeps it;
# their own .zshrc below may still choose another file, as usual.
if [[ "$HISTFILE" == "$TOLMACH_ZDOTDIR"/* ]]; then
  HISTFILE="$ZDOTDIR/.zsh_history"
fi
[[ -f "$ZDOTDIR/.zshrc" ]] && source "$ZDOTDIR/.zshrc"

[[ -o interactive ]] || return 0

# Invisible markers (OSC escape sequences) that tell Tolmach where a prompt
# starts, which command runs and how it ended.
__tolmach_osc() { builtin printf '\e]%s\a' "$1" }

__tolmach_precmd() {
  local ret=$?
  if [[ -n "$__tolmach_running" ]]; then
    __tolmach_osc "133;D;$ret"
    __tolmach_running=
  fi
  __tolmach_osc "7;file://${HOST}${PWD}"
  __tolmach_osc "133;A"
}

__tolmach_preexec() {
  __tolmach_running=1
  local encoded
  encoded="$(builtin print -rn -- "$1" | command base64 | command tr -d '\n')"
  __tolmach_osc "7770;cmd;${TOLMACH_NONCE};${encoded}"
  __tolmach_osc "133;C"
}

autoload -Uz add-zsh-hook
add-zsh-hook precmd __tolmach_precmd
add-zsh-hook preexec __tolmach_preexec
