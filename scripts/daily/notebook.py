"""Build one private Kaggle notebook; this module never executes its contents."""
import json

MODEL = "Wan-AI/Wan2.1-T2V-1.3B-Diffusers"
REVISION = "0fad780a534b6463e45facd96134c9f345acfa5b"
LIMIT_S = 3600
ACCELERATOR = "NvidiaTeslaT4"
# Only literals below plus a JSON-escaped public prompt and random output name travel.
PROGRAM = '''
import os, subprocess, sys
os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
os.environ["HF_HUB_DISABLE_XET"] = "1"
subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--only-binary=:all:",
                "diffusers==0.35.2", "transformers==4.57.3", "accelerate==1.11.0",
                "huggingface-hub==0.36.0", "sentencepiece==0.2.1", "ftfy==6.3.1",
                "imageio==2.37.0", "imageio-ffmpeg==0.6.0"], check=True)
import torch
from huggingface_hub import snapshot_download
from diffusers import WanPipeline, AutoencoderKLWan
from diffusers.utils import export_to_video
if not torch.cuda.is_available():
    raise RuntimeError("GPU required")
folder = snapshot_download(model, revision=revision, token=False,
    allow_patterns=["*.json", "*.safetensors", "tokenizer/spiece.model"])
vae = AutoencoderKLWan.from_pretrained(folder, subfolder="vae", torch_dtype=torch.float32,
                                       local_files_only=True, use_safetensors=True)
vae.enable_tiling()
pipe = WanPipeline.from_pretrained(folder, vae=vae, torch_dtype=torch.float16,
                                   local_files_only=True, use_safetensors=True)
pipe.enable_model_cpu_offload()
with torch.inference_mode():
    frames = pipe(prompt=prompt, width=832, height=480, num_frames=81, num_inference_steps=30,
                  guidance_scale=5.0, generator=torch.Generator(device="cpu").manual_seed(42)).frames[0]
if len(frames) != 81:
    raise RuntimeError("incomplete shot")
export_to_video(frames, filename, fps=16)
'''


def make(owner, slug, prompt):
    values = [MODEL, REVISION, prompt, "/kaggle/working/" + slug + ".mp4"]
    code = "model, revision, prompt, filename = " + json.dumps(values) + "\n" + PROGRAM
    book = dict(nbformat=4, nbformat_minor=5, metadata={"kernelspec": {
        "display_name": "Python 3", "language": "python", "name": "python3"}},
        cells=[dict(id="render", cell_type="code", source=code, outputs=[],
                    execution_count=None, metadata={})])
    meta = dict(id=owner + "/" + slug, title=slug, code_file="render.ipynb",
                language="python", kernel_type="notebook", is_private="true",
                enable_gpu="true", enable_tpu="false", enable_internet="true",
                dataset_sources=[], competition_sources=[], kernel_sources=[], model_sources=[])
    return {"kernel-metadata.json": meta, "render.ipynb": book}
