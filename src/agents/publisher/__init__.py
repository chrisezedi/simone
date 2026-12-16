"""The publisher agent: logs in to the owner's social accounts and posts finished videos.

So far it holds the Google login: ``google_addresses`` (which Google to talk to),
``login_attempts`` (logins in progress), ``google_login`` (the login page and the code exchange)
and ``youtube_channel`` (which channel a login belongs to).
"""
