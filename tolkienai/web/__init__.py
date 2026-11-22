"""The web face (Slice 3) and the client API. Dreamed by Tolkien · Coded by Muse & Claude.

  app.py     every HTTP route, as plain functions of a request — no sockets
  net.py     who may connect at all: this machine and the tailnet, nobody else
  static/    the dashboard page (one HTML file, one script, one stylesheet)

`tolkienai/service.py` owns the socket and hands each request to `WebApp`.
"""
