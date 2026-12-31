# Usage: bview main.rs  or  diff -u old.rs new.rs | bview -l diff
# Pass language and file arguments only. PAGER must be a trusted shell command.
function bview
    # A pipe to a pager would lose auto mode's terminal escaping.
    if not test -t 1; or test -n "$NO_COLOR"; or test "$TERM" = dumb
        command biro $argv
        return $status
    end

    if set -q PAGER
        if test -z "$PAGER"; or test "$PAGER" = cat
            command biro $argv
            return $status
        end
    else if not command -q less
        command biro $argv
        return $status
    end

    if set -q PAGER
        command biro --color=always $argv | command sh -c "$PAGER"
    else
        command biro --color=always $argv | command less -R
    end
    set -l codes $pipestatus
    if test $codes[1] -ne 0
        return $codes[1]
    end
    return $codes[2]
end
