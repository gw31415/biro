# Usage: idiff old.rs new.rs
function idiff
    if test (count $argv) -ne 2
        echo 'Usage: idiff OLD NEW' >&2
        return 2
    end
    command diff -u -- $argv | command biro -l diff
    set -l codes $pipestatus
    if not set -q codes[2]; or test $codes[2] -ne 0
        return 2
    end
    return $codes[1]
end
