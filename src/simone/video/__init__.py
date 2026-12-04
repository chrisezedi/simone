"""The video agent: turns a board brief's script into a short vertical video (ADRs 0034-0038).

Five steps, one module each, run in order by ``make_video_job``:
1. ``finding_pictures``: a real CC photo per frame from Openverse, picked by a vision model,
   with a marked AI picture as the fallback;
2. ``voicing``: the whole script voiced in one text-to-speech call;
3. ``frame_timing``: each frame's share of the voice;
4. ``rendering``: a HyperFrames page of full-screen pictures, rendered to MP4;
5. ``saving``: the MP4 and its ``credits.txt`` copied to ``Downloads/Simone Videos``.

Each step reads and writes only the video's working folder (``video_working_folder``), saving
every output in one piece and checking it first, so a retry skips the steps already done.
"""
