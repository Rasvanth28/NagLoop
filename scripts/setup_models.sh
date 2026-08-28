#!/bin/bash
set -e

echo "Pulling models via Ollama..."
ollama pull qwen2.5-coder:7b
ollama pull qwen2.5:3b
ollama pull llama3:8b-instruct-q4_K_M
ollama pull nomic-embed-text

echo "Downloading Qwen/Qwen2.5-3B-Instruct for MLX Tier 2 training..."
# Ensure huggingface-cli is installed
if ! command -v huggingface-cli &> /dev/null
then
    echo "huggingface-cli could not be found, installing..."
    pip install -U "huggingface_hub[cli]"
fi

# Download the model to a local directory so MLX can use it for LoRA training
huggingface-cli download Qwen/Qwen2.5-3B-Instruct --local-dir models/Qwen2.5-3B-Instruct

echo "Model setup complete!"
