def main():
  import os
  import appyter.ext.multiprocessing
  # load dotenv if present
  os.environ['PYTHONUTF8'] = '1'
  from dotenv import load_dotenv
  load_dotenv()
  # commands are loaded lazily (see appyter.cli)
  from appyter.cli import cli
  cli()

if __name__ == '__main__':
  main()
