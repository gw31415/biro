;; extends
; Unified diff with sibling headers under (source). Stay within the current file.
; Use the old path for deletions and the new path for additions and context.
; Only inject the text after the first byte. Keep each line independent.
((source
   (old_file (filename) @_path) . (new_file)
   . (location)
   . [(location) (addition) (deletion) (context) (special)]*
   . (deletion) @injection.content)
 (#match? @_path "^[^\t]+\\.rs(\t|$)")
 (#set! injection.language "rust")
 (#set! injection.include-children)
 (#offset! @injection.content 0 1 0 0))

((source
   (new_file (filename) @_path)
   . (location)
   . [(location) (addition) (deletion) (context) (special)]*
   . [(addition) (context)] @injection.content)
 (#match? @_path "^[^\t]+\\.rs(\t|$)")
 (#set! injection.language "rust")
 (#set! injection.include-children)
 (#offset! @injection.content 0 1 0 0))

((source
   (old_file (filename) @_path) . (new_file)
   . (location)
   . [(location) (addition) (deletion) (context) (special)]*
   . (deletion) @injection.content)
 (#match? @_path "^[^\t]+\\.py(\t|$)")
 (#set! injection.language "python")
 (#set! injection.include-children)
 (#offset! @injection.content 0 1 0 0))

((source
   (new_file (filename) @_path)
   . (location)
   . [(location) (addition) (deletion) (context) (special)]*
   . [(addition) (context)] @injection.content)
 (#match? @_path "^[^\t]+\\.py(\t|$)")
 (#set! injection.language "python")
 (#set! injection.include-children)
 (#offset! @injection.content 0 1 0 0))
