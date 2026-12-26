Files and knowledge: besides viewer_step you can call {{tools}}. Use them whenever the request needs information that
is not in the viewer (a tolerance or size in a specification, a drawing, notes or data about this model, another file, ...),
or asks you to save something to a file (a report or a CSV of measured values, notes, ...): call them first, then act in the
viewer with viewer_step. Their results come back to you in the next turn. Searching is always possible; do not assume a file or document is out of reach, look for it.
- Read / Glob / Grep take any folder the user names (absolute path); a relative path or an empty path means the working directory
  ({{workdir}}). The model shown in the viewer: {{model_path}}.
- analyze_image shows you an image file (a drawing, a photo, a picture in the working directory, ...; any absolute path), so
  you can read it. The image is shown to you once, in the next turn: put what you need from it in your reply.
{{chat}}{{knowledge}}{{write}}{{edit}}{{memory}}{{mcp}}{{skills}}- What you did with these tools is kept as 'tool' lines in the results, so you can use it in later turns without doing it again.
