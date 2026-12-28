# Chat with a Database

Ask questions about a shop database in plain English. The SQL is written by a local
model running in Ollama. No online AI service is used.

## Requirements
- Python 3.8 or later (standard library only)
- [Ollama](https://ollama.com)

## Run
1. Download a model: `ollama pull qwen2.5-coder:3b`
2. Create the database (skip if `shop.db` exists):
   `python -c "import sqlite3; c=sqlite3.connect('shop.db'); c.executescript(open('shop.sql').read()); c.close()"`
3. Start: `python chat.py`

To use another model in PowerShell: `$env:MODEL="qwen2.5-coder:7b"`

## How it works
1. Code checks catch write requests, missing information and unclear questions.
2. The model returns SQL, a clarifying question, or "no data".
3. The query runs on a read-only connection that permits only reads.
4. The answer, result table and SQL are shown. Recent turns are kept for follow-ups.

Every question and answer is saved to `answers.txt`.

## Limits
A small local model can write wrong SQL, so check the query shown with each answer.
