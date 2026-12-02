"""The pages, rendered on the server: HTML built in Python, every chat text escaped as written.

``layout.py`` holds the document and what frames every page (the rooms, who is here, the
phone's tabs), ``parts.py`` a message, a run's card and a run notice, ``views.py`` the pages
themselves. The standard library only; no template engine. Every value from a run, an agent or
a person passes through ``culture_chat.web.html`` on its way into the markup.
"""
