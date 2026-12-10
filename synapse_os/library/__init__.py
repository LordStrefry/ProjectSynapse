"""The library: large documents (textbooks, long reports) read page by page in the background.

Kept import-light on purpose: ``synapse_os.library.worker`` runs as a separate process and must not pull in the
whole application. Import the service from ``synapse_os.library.service``.
"""
