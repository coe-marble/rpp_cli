# Enable with: eval "$(rpp completion --shell bash)"
# Candidates are NUL-delimited data, never shell code.
_rpp_completion() {
    local candidate
    COMPREPLY=()
    while IFS= read -r -d '' candidate; do
        COMPREPLY+=("$candidate")
    done < <(command rpp _complete "--line=$COMP_LINE" "--point=$COMP_POINT" "--word=$2" 2>/dev/null)

    # Let Readline quote spaces and shell metacharacters in all kinds of names.
    compopt -o filenames 2>/dev/null || :
    if [[ ${#COMPREPLY[@]} -eq 1 && ${COMPREPLY[0]} == */ ]]; then
        compopt -o nospace 2>/dev/null || :
    fi
}

# Preserve command-first groups supplied by the backend.
complete -o nosort -F _rpp_completion rpp
