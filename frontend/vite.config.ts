import { defineConfig } from 'vite';
const proxy = {'/api': 'http://127.0.0.1:8000', '/images': 'http://127.0.0.1:8000'};
export default defineConfig({base:process.env.VITE_BASE||'/',server:{port:5173,strictPort:true,proxy},preview:{port:4173,proxy}});
