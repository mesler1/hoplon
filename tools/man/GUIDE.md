# Manual page tools: which one to use

These read the local system's installed manual pages; none of them changes anything or uses the network. Prefer them to proposing `man` commands in the user's shell.

- **Don't know the exact page name?** Use `search` (`man -k`) or `search_section` (`man -k -s SECTION`) first to find matching pages and their section numbers.
- **Not sure which section a page lives in?** Use `whatis` (`man -f`) to see all sections for a name before fetching a long page.
- **Reading a page:** Use `section_page` when a name exists in more than one section (such as `printf` in 1 and 3, or `passwd` in 1 and 5); otherwise `page`.

Results are cached (60 s for searches, 300 s for pages) and page output is capped at 128 KiB. Exit code 16 means no manual entry matched.
