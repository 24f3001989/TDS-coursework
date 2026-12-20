import spaces
import math
import gradio as gr
from decimal import Decimal


def calc(nums: str) -> dict:
    numbers = [Decimal(x.strip()) for x in nums.split(",")]
    return {
        "code": "TDSH-B0E2FD",
        "sum": math.floor(sum(numbers))
    }


@spaces.GPU(duration=5)
def gpu_status():
    import torch
    return torch.cuda.get_device_name(0)


with gr.Blocks() as demo:
    nums = gr.Textbox(label="Numbers")
    result = gr.JSON()
    gr.Button("Calculate").click(
        calc, inputs=nums, outputs=result, api_name="calc"
    )

    status = gr.Textbox(label="GPU status")
    gr.Button("Check GPU").click(gpu_status, outputs=status)

demo.launch()