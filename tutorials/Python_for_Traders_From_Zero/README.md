# Python Basics From Zero

An eighteen-part series that teaches Python from nothing, in plain words, with examples from trading. One companion notebook, one section per video, in viewing order.

**Playlist:** see the S012 row in the [main README](../../README.md).

**Before you start:** [Jupyter Explained](../Jupyter-Explained/) (Anaconda, the environment, JupyterLab). Nothing else is assumed.

| Part | Video | Topic |
|---|---|---|
| 1 | S012-18 | The terminal for beginners |
| 2 | S012-01 | What programming is |
| 3 | S012-02 | Your first Python program |
| 4 | S012-03 | Variables and types |
| 5 | S012-04 | Numbers and arithmetic |
| 6 | S012-05 | Strings and f-strings |
| 7 | S012-06 | True, False and comparisons |
| 8 | S012-07 | if, elif and else |
| 9 | S012-08 | Lists |
| 10 | S012-09 | Tuples and sets |
| 11 | S012-10 | Dictionaries |
| 12 | S012-11 | for loops |
| 13 | S012-12 | while loops, and Mini-project 1: a trade summary |
| 14 | S012-13 | Functions: the basics |
| 15 | S012-14 | Arguments, defaults and return values |
| 16 | S012-15 | Reading error messages |
| 17 | S012-16 | Modules and imports |
| 18 | S012-17 | Reading and writing files, and Mini-project 2: a trade log |

Part 1 is the last video ID (S012-18) because the terminal comes first in viewing order. The notebook sections follow the viewing order, so "Part 3" in the notebook is S012-02.

## How the checks work

Cells that call `check(...)` print a ✅ or a ❌. A ❌ is not an error in the notebook. It means you have not done that exercise yet, and the hint says what to do. Do the exercise, run the cell again, and watch it turn green. The answers are in the Answers section at the end of the notebook.

The notebook is saved with no outputs, so every number you see comes from your own run. All prices and trades in it are made up.

## Run it

```bash
cd tutorials/Python-Basics-From-Zero
pip install -r requirements.txt          # or: conda env create -f environment.yml
jupyter lab Python_Basics_From_Zero.ipynb
```

The notebook uses only the Python standard library. No market data, account or extra package is needed. Some sections create small files (`hello.py`, `trades.csv` and similar) in temporary or `python_basics` folders so you can see how files and imports work; nothing outside those folders is touched.

## Corrections log

_None yet._
