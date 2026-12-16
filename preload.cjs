'use strict';

const { contextBridge, ipcRenderer } = require('electron');

// A deliberately small bridge. The page never receives Node.js, filesystem,
// process, or arbitrary shell access.
contextBridge.exposeInMainWorld('cutroomNative', {
  version: '1.0.0',
  getEngineStatus: () => ipcRenderer.invoke('cutroom:engine-status'),
  transcribeAudio: (pcmBuffer, language, quality) =>
    ipcRenderer.invoke('cutroom:transcribe-audio', {
      pcmBuffer,
      language: String(language || 'auto'),
      quality: quality === 'fast' ? 'fast' : 'best'
    }),
  saveBlob: (filename, arrayBuffer) =>
    ipcRenderer.invoke('cutroom:save-blob', {
      filename: String(filename || 'cutroom-export.mp4'),
      arrayBuffer
    })
});
