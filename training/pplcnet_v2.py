"""PP-LCNetV2 inspection model for the edge-ai project.

The backbone is a faithful, dependency-free reimplementation of PaddleClas 2.5
``ppcls/arch/backbone/legendary_models/pp_lcnet_v2.py`` (Apache-2.0, PaddlePaddle
Authors). It keeps the published structure: stem, four stages with Rep depthwise
separable blocks, SE in stage 3, split PW in stage 3, shortcut in stage 4,
GlobalAvgPool -> 1x1 conv -> FC.

Adaptations for this project:
  * one grayscale input named ``image`` with shape [batch, 1, H, W], values 0..1,
    replicated to 3 channels so the published stem can be reused unchanged;
  * FC head has 3 classes (contamination, flaw, anomaly) with sigmoid on top so
    the exported model emits probabilities the C++ threshold logic expects;
  * no dropout in the exported model, keeping inference deterministic.

Reference: https://github.com/PaddlePaddle/PaddleClas (PPLCNetV2_base).
"""

from __future__ import annotations

import paddle
import paddle.nn as nn
import paddle.nn.functional as F
from paddle import ParamAttr
from paddle.nn.initializer import KaimingNormal
from paddle.regularizer import L2Decay

# in_channels, kernel_size, split_pw, use_rep, use_se, use_shortcut
NET_CONFIG = {
    "stage1": [64, 3, False, False, False, False],
    "stage2": [128, 3, False, False, False, False],
    "stage3": [256, 5, True, True, True, False],
    "stage4": [512, 5, False, True, False, True],
}
CLASS_NAMES = ("contamination", "flaw", "anomaly")


def make_divisible(value: int, divisor: int = 8, min_value: int | None = None) -> int:
    if min_value is None:
        min_value = divisor
    new_value = max(min_value, int(value + divisor / 2) // divisor * divisor)
    if new_value < 0.9 * value:
        new_value += divisor
    return new_value


class ConvBNLayer(nn.Layer):
    def __init__(self, in_channels, out_channels, kernel_size, stride, groups=1, use_act=True):
        super().__init__()
        self.use_act = use_act
        self.conv = nn.Conv2D(
            in_channels=in_channels,
            out_channels=out_channels,
            kernel_size=kernel_size,
            stride=stride,
            padding=(kernel_size - 1) // 2,
            groups=groups,
            weight_attr=ParamAttr(initializer=KaimingNormal()),
            bias_attr=False,
        )
        self.bn = nn.BatchNorm2D(
            out_channels,
            weight_attr=ParamAttr(regularizer=L2Decay(0.0)),
            bias_attr=ParamAttr(regularizer=L2Decay(0.0)),
        )
        if use_act:
            self.act = nn.ReLU()

    def forward(self, x):
        x = self.bn(self.conv(x))
        return self.act(x) if self.use_act else x


class SEModule(nn.Layer):
    def __init__(self, channel, reduction=4):
        super().__init__()
        self.avg_pool = nn.AdaptiveAvgPool2D(1)
        self.conv1 = nn.Conv2D(channel, channel // reduction, 1)
        self.conv2 = nn.Conv2D(channel // reduction, channel, 1)
        self.relu = nn.ReLU()
        self.sigmoid = nn.Sigmoid()

    def forward(self, x):
        attention = self.sigmoid(self.conv2(self.relu(self.conv1(self.avg_pool(x)))))
        return paddle.multiply(x=x, y=attention)


class RepDepthwiseSeparable(nn.Layer):
    """Depthwise separable block with optional Rep, SE, split-PW and shortcut."""

    def __init__(self, in_channels, out_channels, stride, dw_size=3,
                 split_pw=False, use_rep=False, use_se=False, use_shortcut=False):
        super().__init__()
        self.use_rep = use_rep
        self.use_se = use_se
        self.use_shortcut = use_shortcut
        self.stride = stride
        rep_sizes = [dw_size, dw_size - 2, 1] if use_rep else [dw_size]

        self.dw_branches = nn.LayerList([
            ConvBNLayer(in_channels, in_channels, size, stride,
                        groups=in_channels, use_act=False)
            for size in rep_sizes
        ])
        self.dw_act = nn.ReLU()

        # Split PW: compress then expand (used in stage 3 of PPLCNetV2_base).
        if split_pw:
            reduced = make_divisible(out_channels * 0.4)
            self.pw = nn.Sequential(
                ConvBNLayer(in_channels, reduced, 1, 1),
                ConvBNLayer(reduced, out_channels, 1, 1, use_act=False),
            )
        else:
            self.pw = ConvBNLayer(in_channels, out_channels, 1, 1, use_act=False)

        if use_se:
            self.se = SEModule(out_channels)
        if use_shortcut and stride == 1 and in_channels == out_channels:
            self.shortcut = True

    def forward(self, x):
        identity = x
        if self.use_rep:
            x = self.dw_act(sum(branch(x) for branch in self.dw_branches))
        else:
            x = self.dw_act(self.dw_branches[0](x))
        x = self.pw(x)
        if self.use_se:
            x = self.se(x)
        if getattr(self, "shortcut", False):
            x = x + identity
        return x


class PPLCNetV2(nn.Layer):
    """Published PPLCNetV2_base topology, parameterised by width scale and depth."""

    def __init__(self, scale: float = 1.0, depths=(2, 2, 6, 2), class_num: int = 3,
                 class_expand: int = 1280):
        super().__init__()
        c = lambda base: make_divisible(int(base * scale))
        self.stem = nn.Sequential(
            ConvBNLayer(3, c(32), 3, 2),
            RepDepthwiseSeparable(c(32), c(64), 1, dw_size=3),
        )
        self.stages = nn.LayerList()
        for stage_index, key in enumerate(NET_CONFIG):
            in_ch, kernel, split_pw, use_rep, use_se, use_shortcut = NET_CONFIG[key]
            blocks = []
            for block_index in range(depths[stage_index]):
                first = block_index == 0
                blocks.append(RepDepthwiseSeparable(
                    in_channels=c(in_ch if first else in_ch * 2),
                    out_channels=c(in_ch * 2),
                    stride=2 if first else 1,
                    dw_size=kernel,
                    split_pw=split_pw,
                    use_rep=use_rep,
                    use_se=use_se,
                    use_shortcut=use_shortcut,
                ))
            self.stages.append(nn.Sequential(*blocks))

        self.avg_pool = nn.AdaptiveAvgPool2D(1)
        expanded = class_expand if scale >= 1.0 else max(128, c(class_expand))
        self.last_conv = nn.Conv2D(c(NET_CONFIG["stage4"][0] * 2), expanded, 1, bias_attr=False)
        self.act = nn.ReLU()
        self.flatten = nn.Flatten(start_axis=1, stop_axis=-1)
        self.fc = nn.Linear(expanded, class_num)

    def forward(self, x):
        x = self.stem(x)
        for stage in self.stages:
            x = stage(x)
        x = self.act(self.last_conv(self.avg_pool(x)))
        return self.fc(self.flatten(x))


class InspectionNet(nn.Layer):
    """Exportable model: grayscale [N,1,H,W] in, 3 probabilities [N,3] out."""

    def __init__(self, scale: float = 1.0, depths=(2, 2, 6, 2)):
        super().__init__()
        self.backbone = PPLCNetV2(scale=scale, depths=depths, class_num=len(CLASS_NAMES))

    def forward(self, image):
        rgb = paddle.repeat_interleave(image, 3, axis=1)  # [N,3,H,W]
        logits = self.backbone(rgb)
        return F.sigmoid(logits)
