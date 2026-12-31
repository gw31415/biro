;; extends
; Unified diff with sibling headers under (source). Stay within the current file.
; Use the old path for deletions and the new path for additions and context.
; Strip TAB timestamps and paired quotes, then keep the suffix or basename.
; Only inject the text after the first byte. Keep each line independent.
((source
   (old_file (filename) @injection.language) . (new_file)
   . (location)
   . [(location) (addition) (deletion) (context) (special)]*
   . (deletion) @injection.content)
 (#gsub! @injection.language "\t.*$" "")
 (#gsub! @injection.language "^\"(.*)\"$" "%1")
 (#gsub! @injection.language "^.*/" "")
 (#gsub! @injection.language "^.+%.([^%.]+)$" "%1")
 (#set! injection.include-children)
 (#offset! @injection.content 0 1 0 0))

((source
   (new_file (filename) @injection.language)
   . (location)
   . [(location) (addition) (deletion) (context) (special)]*
   . [(addition) (context)] @injection.content)
 (#gsub! @injection.language "\t.*$" "")
 (#gsub! @injection.language "^\"(.*)\"$" "%1")
 (#gsub! @injection.language "^.*/" "")
 (#gsub! @injection.language "^.+%.([^%.]+)$" "%1")
 (#set! injection.include-children)
 (#offset! @injection.content 0 1 0 0))
