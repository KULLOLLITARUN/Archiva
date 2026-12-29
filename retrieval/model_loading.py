"""retrieval/model_loading.py: open a Hugging Face model from disk when it is there."""


def load_local_first(model_class, name: str):
    """
    Loading a model by name asks the Hugging Face site about each of its files,
    even when all of them are already on disk. That took 18 of the 20 seconds
    the models needed at startup. Go online only when the copy on disk is
    missing or incomplete: the first run, or a new model name in .env.
    """
    try:
        return model_class(name, local_files_only=True)
    except Exception:
        return model_class(name)
