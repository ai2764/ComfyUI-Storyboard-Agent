# ComfyUI Storyboard Agent

Turn one annotated director’s board into a sequence of H3 clips. The local agent reads the story and shot directions, crops cast and location references, selects keyframes, and writes each shot’s prompt. Your connected ComfyUI graph renders the video.

[Open the sample board](examples/the-next-stop.png) · [Pika six-step workflow](examples/pika-six-step.json) · [Workflow with optional upscale](examples/pika-six-step-with-upscale.json) · [English storyboard prompt](examples/storyboard-prompt.txt)

## Install

1. Put this directory in `ComfyUI/custom_nodes/ComfyUI-Storyboard-Agent`. If you already use a Shot Workspace build that registers the same nodes or routes, use a separate ComfyUI installation or disable the older copy first.
2. Using the Python environment that launches ComfyUI, run `python -m pip install -r requirements.txt` from this directory. Install FFmpeg and ffprobe on your PATH.
3. Use a ComfyUI build with native MiniMax H3 Ref2AV, video and audio VAEs, and video output. For the sample’s continuous ending, install [ComfyUI-H3-Motion-Context](https://github.com/NikoDemon80/ComfyUI-H3-Motion-Context). Restart ComfyUI and refresh your browser.
4. Open [pika-six-step.json](examples/pika-six-step.json) in ComfyUI. Select your own compatible model files in the loaders. Model weights are not included.

| Loader | Example model |
| --- | --- |
| Diffusion model | `Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8.safetensors` |
| Text encoder | `qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors` |
| Video and audio VAEs | `minimax_h3_video_vae_fp16.safetensors` and `minimax_h3_audio_vae_fp32.safetensors` |
| Ref2AV LoRA | `pika_h3_flex_ref2va_v1_bf16.safetensors` |

## Try The Next Stop

1. Start an OpenAI-compatible local server with image input and tool calling. In **Import → Settings → Model connection**, enter your base URL, including `/v1`, and replace both model IDs. The same capable vision model can fill both roles. If required, enter the name of an environment variable containing the key. Keep actual keys out of the workflow.
2. Click **Test vision connection**. The model should describe a blue square. This tests the vision endpoint only. Save your connection.
3. Click **Load example · The Next Stop** on an empty node. You can also upload the [PNG](examples/the-next-stop.png) from disk. The sample button uses a 960 × 544 output canvas. A manual upload starts at 1024 × 576. Loading the board creates a local project without generating anything.
4. Click **Analyze storyboard**. Look for six shots totaling 23 seconds. Shot 03 starts with an open buckle. The 1672 × 941 reference is embedded in the board. It needs no separate upload. The board also contains Mia, Tao, the stop, the cabin and two states of the bus.
5. Click **Generate shot** to test a single shot or **Run all shots** to write prompts and render the sequence in order. Use the buttons inside the component. The agent can reuse matching completed takes. In **Results**, click **Assemble film** once all six takes have finished.

## Free VRAM before video generation

If LM Studio and H3 share a GPU, enable **Unload LLM before video generation** under **Import → Settings → Model connection** and click **Save connection**. It defaults to off. Leave it off for shared servers or providers without LM Studio's native model management API.

**Generate shot** prepares the prompt first. **Run all shots** prepares all missing or stale prompts up front, then unloads the configured vision and text models once before the first new render. Reusing all takes skips unloading. Analysis alone keeps the models loaded. If unloading fails, video generation stops and the prepared prompts stay saved. Enable automatic loading in LM Studio or reload the models before the next authoring request.

## Continuity and optional enhancement

Shots run independently by default. An explicit adjacent no-cut instruction lets the agent select **Motion Context / previous shot**. For this board, Shot 05 says “CONTINUE INTO 06 · NO CUT”. During the Shot 06 request the component adds a temporary Motion Context branch to the connected H3 workflow, reads the preceding clip’s tail and trims the overlap. The saved canvas stays unchanged. The usual prefix is 22 video frames, or 5 for a short source with 5–21 frames. Both shots need the same dimensions. If the extension is unavailable, set the shot to **Independent shot**. A graph with its own prewired context uses **External Workflow** instead.

For optional reference enhancement, open [the two-branch workflow](examples/pika-six-step-with-upscale.json). Its **keyframe_upscale** port connects to **Keyframe Upscale Input**. Select matching Qwen Image 2.1 diffusion, text encoder and VAE files. Click **Refine / Upscale** on a reference, then choose the original or enhanced reference. This branch is optional. The alternative tela backend supports independent shots only.

## Make your own board

Copy the [English prompt](examples/storyboard-prompt.txt) into your image generator and replace the final placeholder with your story. Use clear gutters, readable directions, separate reference images and distinct starting poses. The included sample is a high-resolution layout assembled from image assets. A fresh generation will vary, even with the same seed.

Keep ComfyUI on a trusted network. The configured model server receives board previews, reference images and text. ComfyUI stores projects under its user directory in `shot_workspace/storyboards`, with imported image assets under `input/storyboard_agent`. Exported workflows may contain local project IDs and connection settings. Review them before sharing.

## Development

Run `python -m unittest discover -s tests` from the repository root. The tests use temporary projects and do not queue live video jobs.
