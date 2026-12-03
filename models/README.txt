# 模型目录说明

把 faster-whisper（CTranslate2 格式）模型放在这里，例如：

    models/
      small/
        config.json
        model.bin          （约 480 MB）
        tokenizer.json
        vocabulary.txt

工具会自动按 `models/<尺寸>/` 查找；也可用 --model-dir 指定任意目录。
模型随工具目录一起拷贝，换电脑无需重新下载。

日常不用手动折腾这里：打开网页 →「配置」页 → 「转写模型」下拉即可切换，
选中本地没有的尺寸时，第一次转写会自动下载到 `models/<尺寸>/`。

## 支持的尺寸（越大越准、越慢）

    tiny  base  small  medium  large-v3

## 如何获取模型

方式一（推荐，离线可用）：把已有的 faster-whisper 模型目录整体复制进来。

方式二：用 Python 自动下载（需要联网；国内直连 huggingface.co 基本不通，
默认走 hf-mirror 镜像，官方站可设 VIDEO_TRANSCRIBER_HF_ENDPOINT=https://huggingface.co）：

    from faster_whisper.utils import download_model
    download_model("small", output_dir=r"<本工具目录>\models\small")

下载完成后，模型文件就在 models\small\ 下（含 model.bin），直接可用。

方式三：国内网络可用魔搭（ModelScope）仓库 pengzhendong/faster-whisper-small 下载同名文件。