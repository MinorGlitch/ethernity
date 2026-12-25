# Run through record_backup.py, which prepares synthetic inputs and isolated settings.
# All navigation is through the real app. No UI state or success messages are mocked.
Output terminal.mp4
Output terminal.ascii
Require ethernity
Set Shell "bash"
Set FontFamily "Menlo, DejaVu Sans Mono, monospace"
Set FontSize 24
Set Columns 120
Set Rows 36
Set Padding 12
Set Framerate 15
Set CursorBlink false
Set TypingSpeed 60ms
Set Theme {"background":"#0E1017","foreground":"#E9E7E1","cursor":"#8FA8FF"}
Env TERM "xterm-256color"
Hide
Type@1ms "cd work && ethernity"
Enter
Wait+Screen@15s /Turn files into pages/
Sleep 1s
Show
Sleep 3s
Enter
Wait+Screen /documents/
Sleep 2s
# Mark the folder with both files in it.
Space
Wait+Screen@15s /2 files/
Sleep 4s
Screenshot recovery.png
Sleep 2s
Type "r"
Wait+Screen@30s /Create this backup\?/
Sleep 1s
Screenshot review.png
Sleep 5s
Enter
Wait+Screen@90s /Your backup is ready/
Sleep 1s
Screenshot success.png
Screenshot checked.png
Sleep 6s
Hide
Escape
Sleep 1s
Type "q"
Sleep 500ms
