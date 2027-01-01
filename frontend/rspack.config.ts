import { readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { defineConfig } from '@rspack/cli'
import { rspack, type Configuration } from '@rspack/core'

const dev = process.env.NODE_ENV !== 'production' && !process.argv.includes('production')
const targets = ['chrome >= 105', 'edge >= 105', 'safari >= 16', 'firefox >= 110']
const root = path.dirname(fileURLToPath(import.meta.url))
const { version } = JSON.parse(
  readFileSync(new URL('./package.json', import.meta.url), 'utf8')
) as { version: string }

const cssLoader = {
  loader: 'builtin:lightningcss-loader',
  options: { targets },
}

export const createConfig = (): Configuration => ({
  mode: dev ? 'development' : 'production',
  entry: './src/main.tsx',
  output: {
    path: path.resolve(root, 'dist'),
    publicPath: '/',
    filename: 'static/js/[name].[contenthash:8].js',
    chunkFilename: 'static/js/async/[name].[contenthash:8].js',
    cssFilename: 'static/css/[name].[contenthash:8].css',
    cssChunkFilename: 'static/css/async/[name].[contenthash:8].css',
    assetModuleFilename: 'static/media/[name].[contenthash:8][ext]',
    clean: true,
  },
  devtool: dev ? 'cheap-module-source-map' : false,
  lazyCompilation: false,
  resolve: {
    extensions: ['.tsx', '.ts', '.js'],
    extensionAlias: { '.js': ['.ts', '.tsx', '.js'] },
  },
  module: {
    parser: { 'css/module': { namedExports: false } },
    generator: { 'css/module': { localIdentName: '[local]-[hash:6]' } },
    rules: [
      { test: /\.module\.css$/, type: 'css/module', use: [cssLoader] },
      { test: /\.css$/, exclude: /\.module\.css$/, type: 'css', use: [cssLoader] },
      {
        test: /\.(j|t)sx?$/,
        exclude: /[\\/]node_modules[\\/]/,
        loader: 'builtin:swc-loader',
        options: {
          jsc: {
            parser: { syntax: 'typescript', tsx: true },
            transform: { react: { runtime: 'automatic', development: dev } },
            externalHelpers: true,
          },
          env: { targets },
        },
        type: 'javascript/auto',
      },
      { test: /\.(woff2?|ttf)$/, type: 'asset/resource' },
    ],
  },
  plugins: [
    new rspack.HtmlRspackPlugin({
      template: './src/index.html',
      scriptLoading: 'defer',
      meta: { 'application-version': version },
    }),
    new rspack.DefinePlugin({ __API_ORIGIN__: JSON.stringify('') }),
    new rspack.CopyRspackPlugin({
      patterns: [
        { from: path.resolve(root, '..', 'LICENSE'), to: 'LICENSE', toType: 'file' },
        { from: path.resolve(root, 'src/assets/favicon.ico'), to: 'favicon.ico', toType: 'file' },
        { from: path.resolve(root, 'src/assets/favicon.png'), to: 'favicon.png', toType: 'file' },
        { from: path.resolve(root, 'src/assets/favicon.svg'), to: 'favicon.svg', toType: 'file' },
        { from: path.resolve(root, 'src/assets/icon-192.png'), to: 'icon-192.png', toType: 'file' },
        { from: path.resolve(root, 'src/assets/icon-512.png'), to: 'icon-512.png', toType: 'file' },
        {
          from: path.resolve(root, 'src/assets/manifest.webmanifest'),
          to: 'manifest.webmanifest',
          toType: 'file',
        },
        {
          from: path.resolve(root, 'node_modules/pdfjs-dist/build/pdf.worker.min.mjs'),
          to: 'static/js/pdf.worker.min.js',
          toType: 'file',
        },
        {
          from: path.resolve(root, 'node_modules/pdfjs-dist/cmaps'),
          to: 'static/pdfjs/cmaps',
          toType: 'dir',
        },
        {
          from: path.resolve(root, 'node_modules/pdfjs-dist/standard_fonts'),
          to: 'static/pdfjs/standard_fonts',
          toType: 'dir',
        },
      ],
    }),
  ],
  performance: { hints: false },
  devServer: {
    port: 8090,
    host: '127.0.0.1',
    proxy: [
      {
        context: ['/api'],
        target: 'http://127.0.0.1:8765',
        changeOrigin: false,
      },
    ],
  },
})

export default defineConfig(createConfig())
