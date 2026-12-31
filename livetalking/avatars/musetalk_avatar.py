###############################################################################
#  Copyright (C) 2024 LiveTalking@lipku https://github.com/lipku/LiveTalking
#  email: lipku@foxmail.com
# 
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#  
#       http://www.apache.org/licenses/LICENSE-2.0
# 
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
###############################################################################
#
#  MuseTalk 数字人 — 迁移自 musereal.py + museasr.py
#

import math
import torch
import numpy as np

import subprocess
import os
import json
import random
import threading
import time
import torch.nn.functional as F
import cv2
import glob
import pickle

import queue
from queue import Queue
from threading import Thread, Event
import torch.multiprocessing as mp

from avatars.musetalk.utils.utils import get_file_type,get_video_fps,datagen
from avatars.musetalk.myutil import get_image_blending
from avatars.musetalk.utils.utils import load_all_model
from avatars.musetalk.whisper.audio2feature import Audio2Feature

from avatars.audio_features.whisper import WhisperASR
import asyncio
from av import AudioFrame, VideoFrame
from avatars.base_avatar import BaseAvatar

from tqdm import tqdm
from utils.logger import logger
from utils.image import read_imgs, mirror_index
from utils.device import initialize_device
from registry import register

device = initialize_device()
logger.info('Using {} for inference.'.format(device))

def load_model():
    # load model weights
    vae, unet, pe = load_all_model()
    #device = torch.device("cuda" if torch.cuda.is_available() else ("mps" if (hasattr(torch.backends, "mps") and torch.backends.mps.is_available()) else "cpu"))
    timesteps = torch.tensor([0], device=device)
    pe = pe.half().to(device)
    vae.vae = vae.vae.half().to(device)
    unet.model = unet.model.half().to(device)
    # Initialize audio processor and Whisper model
    audio_processor = Audio2Feature(model_path="./models/whisper")
    return vae, unet, pe, timesteps, audio_processor

def load_avatar(avatar_id):
    avatar_path = f"./data/avatars/{avatar_id}"
    full_imgs_path = f"{avatar_path}/full_imgs" 
    coords_path = f"{avatar_path}/coords.pkl"
    latents_out_path= f"{avatar_path}/latents.pt"
    video_out_path = f"{avatar_path}/vid_output/"
    mask_out_path =f"{avatar_path}/mask"
    mask_coords_path =f"{avatar_path}/mask_coords.pkl"
    avatar_info_path = f"{avatar_path}/avator_info.json"

    input_latent_list_cycle = torch.load(latents_out_path)
    with open(coords_path, 'rb') as f:
        coord_list_cycle = pickle.load(f)
    frame_list_cycle = None
    input_img_list = glob.glob(os.path.join(full_imgs_path, '*.[jpJP][pnPN]*[gG]'))
    input_img_list = sorted(input_img_list, key=lambda x: int(os.path.splitext(os.path.basename(x))[0]))
    frame_list_cycle = read_imgs(input_img_list)
    with open(mask_coords_path, 'rb') as f:
        mask_coords_list_cycle = pickle.load(f)
    input_mask_list = glob.glob(os.path.join(mask_out_path, '*.[jpJP][pnPN]*[gG]'))
    input_mask_list = sorted(input_mask_list, key=lambda x: int(os.path.splitext(os.path.basename(x))[0]))
    mask_list_cycle = read_imgs(input_mask_list)
    return frame_list_cycle,mask_list_cycle,coord_list_cycle,mask_coords_list_cycle,input_latent_list_cycle

@torch.no_grad()
def warm_up(batch_size,model):
    # 预热函数
    print('warmup model...')
    vae, unet, pe, timesteps, audio_processor = model
    whisper_batch = np.ones((batch_size, 50, 384), dtype=np.uint8)
    latent_batch = torch.ones(batch_size, 8, 32, 32).to(unet.device)

    audio_feature_batch = torch.from_numpy(whisper_batch)
    audio_feature_batch = audio_feature_batch.to(device=unet.device, dtype=unet.model.dtype)
    audio_feature_batch = pe(audio_feature_batch)
    latent_batch = latent_batch.to(dtype=unet.model.dtype)
    pred_latents = unet.model(latent_batch,
                              timesteps,
                              encoder_hidden_states=audio_feature_batch).sample
    vae.decode_latents(pred_latents)    

@register("avatar", "musetalk")
class MuseReal(BaseAvatar):
    @torch.no_grad()
    def __init__(self, opt, model, avatar):
        super().__init__(opt)

        #self.fps = opt.fps # 20 ms per frame

        # self.batch_size = opt.batch_size
        # self.idx = 0
        # self.res_frame_queue = mp.Queue(self.batch_size*2)

        self.vae, self.unet, self.pe, self.timesteps, self.audio_processor = model

        self.frame_list_cycle,self.mask_list_cycle,self.coord_list_cycle,self.mask_coords_list_cycle, self.input_latent_list_cycle = avatar

        # ── Auto Motion Pool (multi-clip seamless lip-sync cycling) ──
        self._pool_lock = threading.Lock()
        self.motion_clips = {opt.avatar_id: avatar}
        self.pool_meta = []
        self.pool_auto_cycle = True
        self.clip_weights = {}
        self.enabled_clip_ids = []
        self.current_clip_id = opt.avatar_id
        self.pending_clip_id = None
        self._pool_frame_idx = 0
        self.clip_switches = 0
        self._init_motion_pool(opt.avatar_id, avatar)

        self.asr = WhisperASR(opt,self,self.audio_processor)
        self.asr.warm_up()

    def _init_motion_pool(self, primary_id: str, primary_avatar):
        pool_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "motion_pool.json")
        if os.path.isfile(pool_path):
            try:
                with open(pool_path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                self.pool_auto_cycle = bool(cfg.get("auto_cycle", True))
                clips = cfg.get("clips", []) or []
                for item in clips:
                    cid = str(item.get("id", "")).strip()
                    if not cid:
                        continue
                    lat_path = f"./data/avatars/{cid}/latents.pt"
                    if cid != primary_id and not os.path.isfile(lat_path):
                        logger.info(f"[MotionPool] skip missing clip '{cid}'")
                        continue
                    if cid not in self.motion_clips:
                        try:
                            self.motion_clips[cid] = load_avatar(cid)
                            logger.info(f"[MotionPool] loaded '{cid}' ({len(self.motion_clips[cid][0])} frames)")
                        except Exception as exc:
                            logger.warning(f"[MotionPool] failed loading '{cid}': {exc}")
                            continue
                    weight = max(1, int(item.get("weight", 1) or 1))
                    enabled = bool(item.get("enabled", True))
                    self.pool_meta.append({
                        "id": cid,
                        "label": str(item.get("label", cid)),
                        "weight": weight,
                        "tags": list(item.get("tags", []) or []),
                        "enabled": enabled,
                        "frames": len(self.motion_clips[cid][0]),
                    })
                    self.clip_weights[cid] = weight
                    if enabled:
                        self.enabled_clip_ids.append(cid)
            except Exception as exc:
                logger.warning(f"[MotionPool] config load error: {exc}")

        if not self.pool_meta:
            self.pool_meta = [{
                "id": primary_id,
                "label": primary_id,
                "weight": 1,
                "tags": ["idle"],
                "enabled": True,
                "frames": len(primary_avatar[0]),
            }]
            self.clip_weights[primary_id] = 1
        if not self.enabled_clip_ids:
            self.enabled_clip_ids = [primary_id]
        if self.current_clip_id not in self.enabled_clip_ids:
            self.current_clip_id = self.enabled_clip_ids[0]
        logger.info(f"[MotionPool] ready | loaded={len(self.motion_clips)} | enabled={len(self.enabled_clip_ids)} | auto_cycle={self.pool_auto_cycle}")

    def get_motion_pool_status(self):
        with self._pool_lock:
            items = []
            for m in self.pool_meta:
                row = dict(m)
                row["enabled"] = m["id"] in self.enabled_clip_ids
                row["playing"] = m["id"] == self.current_clip_id
                row["thumb_url"] = f"/api/avatars/{m['id']}/thumb"
                items.append(row)
            return {
                "auto_cycle": self.pool_auto_cycle,
                "current_clip_id": self.current_clip_id,
                "pending_clip_id": self.pending_clip_id or "",
                "loaded_count": len(self.motion_clips),
                "enabled_count": len(self.enabled_clip_ids),
                "clip_switches": self.clip_switches,
                "clips": items,
            }

    def update_motion_pool(self, auto_cycle=None, enabled_ids=None, next_clip=None):
        with self._pool_lock:
            if auto_cycle is not None:
                self.pool_auto_cycle = bool(auto_cycle)
            if enabled_ids is not None:
                valid = [cid for cid in enabled_ids if cid in self.motion_clips]
                if valid:
                    self.enabled_clip_ids = valid
                    if self.current_clip_id not in self.enabled_clip_ids:
                        self.current_clip_id = self.enabled_clip_ids[0]
                        self._pool_frame_idx = 0
            if next_clip and next_clip in self.motion_clips:
                self.pending_clip_id = next_clip
        return self.get_motion_pool_status()

    def _pick_next_clip_locked(self) -> str:
        if self.pending_clip_id and self.pending_clip_id in self.motion_clips:
            chosen = self.pending_clip_id
            self.pending_clip_id = None
            return chosen
        if not self.pool_auto_cycle or len(self.enabled_clip_ids) <= 1:
            return self.current_clip_id if self.current_clip_id in self.enabled_clip_ids else self.enabled_clip_ids[0]
        candidates = [cid for cid in self.enabled_clip_ids if cid != self.current_clip_id]
        if not candidates:
            return self.current_clip_id
        weights = [max(1, int(self.clip_weights.get(cid, 1))) for cid in candidates]
        return random.choices(candidates, weights=weights, k=1)[0]

    def step_frame_coords(self, count: int):
        refs = []
        with self._pool_lock:
            for _ in range(count):
                clip_data = self.motion_clips.get(self.current_clip_id)
                if clip_data is None:
                    self.current_clip_id = self.enabled_clip_ids[0]
                    clip_data = self.motion_clips[self.current_clip_id]
                    self._pool_frame_idx = 0
                length = len(clip_data[0])
                if self._pool_frame_idx >= length:
                    next_id = self._pick_next_clip_locked()
                    if next_id != self.current_clip_id:
                        self.clip_switches += 1
                    self.current_clip_id = next_id
                    self._pool_frame_idx = 0
                    clip_data = self.motion_clips[self.current_clip_id]
                refs.append((self.current_clip_id, self._pool_frame_idx))
                self._pool_frame_idx += 1
        return refs

    @torch.no_grad()
    def inference_batch_coords(self, frame_refs, audiofeat_batch):
        whisper_batch = np.stack(audiofeat_batch)
        latent_batch = []
        for cid, fidx in frame_refs:
            latents = self.motion_clips[cid][4]
            idx = fidx % len(latents)
            latent_batch.append(latents[idx])
        latent_batch = torch.cat(latent_batch, dim=0)

        audio_feature_batch = torch.from_numpy(whisper_batch)
        audio_feature_batch = audio_feature_batch.to(device=self.unet.device,
                                                     dtype=self.unet.model.dtype)
        audio_feature_batch = self.pe(audio_feature_batch)
        latent_batch = latent_batch.to(dtype=self.unet.model.dtype)

        pred_latents = self.unet.model(latent_batch,
                                       self.timesteps,
                                       encoder_hidden_states=audio_feature_batch).sample
        return self.vae.decode_latents(pred_latents)
    

    @torch.no_grad()
    def inference_batch(self, index, audiofeat_batch):
        # 这里的 index 是针对当前 avatar 的索引
        # 返回一个 batch 的推理结果，batch 大小由 self.batch_size 决定
        length = len(self.input_latent_list_cycle)
        whisper_batch = np.stack(audiofeat_batch)
        latent_batch = []
        for i in range(self.batch_size):
            idx = mirror_index(length, index + i)
            latent = self.input_latent_list_cycle[idx]
            latent_batch.append(latent)
        latent_batch = torch.cat(latent_batch, dim=0)
        
        audio_feature_batch = torch.from_numpy(whisper_batch)
        audio_feature_batch = audio_feature_batch.to(device=self.unet.device,
                                                        dtype=self.unet.model.dtype)
        audio_feature_batch = self.pe(audio_feature_batch)
        latent_batch = latent_batch.to(dtype=self.unet.model.dtype)

        pred_latents = self.unet.model(latent_batch, 
                                    self.timesteps, 
                                    encoder_hidden_states=audio_feature_batch).sample
        pred = self.vae.decode_latents(pred_latents)
        return pred

    def paste_back_frame(self,pred_frame,idx):
        if isinstance(idx, tuple):
            cid, fidx = idx
            frames, masks, coords, mask_coords, _ = self.motion_clips[cid]
            fidx = fidx % len(frames)
            bbox = coords[fidx]
            ori_frame = frames[fidx].copy()
            mask = masks[fidx]
            mask_crop_box = mask_coords[fidx]
        else:
            bbox = self.coord_list_cycle[idx]
            ori_frame = self.frame_list_cycle[idx].copy()
            mask = self.mask_list_cycle[idx]
            mask_crop_box = self.mask_coords_list_cycle[idx]
        x1, y1, x2, y2 = bbox

        res_frame = cv2.resize(pred_frame.astype(np.uint8),(x2-x1,y2-y1))
        combine_frame = get_image_blending(ori_frame,res_frame,bbox,mask,mask_crop_box)
        return combine_frame
            
