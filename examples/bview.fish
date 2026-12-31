# Usage: bview main.rs  or  diff -u old.rs new.rs | bview -l diff
# Pass language and file arguments only. PAGER must be a trusted shell command.
function bview
    if not test -t 1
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

    set -l mode always
    if test -n "$NO_COLOR"; or test "$TERM" = dumb
        set mode never
    end
    if set -q PAGER
        command biro --color=$mode $argv | command sh -c "$PAGER"
    else
        command biro --color=$mode $argv | command less -R
    end
    set -l codes $pipestatus
    if test $codes[1] -ne 0
        return $codes[1]
    end
    return $codes[2]
end
