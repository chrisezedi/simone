"""The video agent: turns a board brief's script into a short vertical card video (the editorial
stack look, ``cards/``), made one at a time in the server's video lane (``board_video_job``).

Here, beside the card code: the voice (``voicing``), word and frame timing, the HyperFrames render
wrapper, the tools check, the cost ledger, video library folder naming, and Wikimedia Commons for
real photos and videos. Every output is saved in the video's working folder in one piece
(``video_working_folder``), so a retry skips what is already done.
"""
