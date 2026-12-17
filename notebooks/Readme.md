## Notebook Examples

In this folder you can find [jupyter notebook](https://jupyter.org/) examples to illustrate how to automate certain aspects of, and around ilastik from Python.

The structure in each folder will follow the same scheme:

```tree
notebooks/
├── subfolder  # for a certain task
│   ├── task.ipynb  # Notebook illustrating how to perform the task
│   └── environment.yml  # conda environment definition needed to run the notebook
├── ...
```

We use _conda_ for Python-based projects and recommend it for scientific Python development.
It is assumed that you have already installed _conda_ and are familiar with using a Terminal.

In order to run the notebook type the following in a Terminal/Command Line:

Note: conda has to be configured with [_strict channel priority_](https://conda.io/projects/conda/en/latest/user-guide/tasks/manage-channels.html#strict-channel-priority) in order to produce consistent environments.


```bash
# make sure to use strict channel priority - this setting is global but in general a good idea
conda config --set channel_priority strict

# create n environment - make sure to choose an appropriate <environment_name>
$ conda env create -n <environment_name> -f environment.yml
# this will produce a lot of output

$ conda activate <environment_name>

# start the notebook server in the current folder
$ jupyter notebook --notebook-dir .

# to close the server hit `ctrl + c` in the terminal shut down the server by confirming with `y`
```

### New API examples

- [Neural Network Classification](neural_network_classification_api/neural-network-classification-api.ipynb)
- [Trainable Domain Adaptation](trainable_domain_adaptation_api/trainable-domain-adaptation-api.ipynb)
- [Object Classification](object_classification_api/object-classification-api.ipynb)
- [Conservation Tracking ("Tracking")](conservation_tracking_api/conservation-tracking-api.ipynb)
- [Animal Conservation Tracking ("Animal Tracking")](animal_conservation_tracking_api/animal-conservation-tracking-api.ipynb)
- [Structured Learning Tracking ("Tracking with Learning")](structured_tracking_api/structured-tracking-api.ipynb)

The published `ilastik-core` does not yet include these APIs, so you need to set up the Python environment using this checkout (step 3-5 in [CONTRIBUTING.md](CONTRIBUTING.md), i.e. `conda create -n ilastik-api -f dev/environment-dev.yml`, `conda activate ilastik-api`, `pip install -e ilastik`), and then install jupyter (`conda install notebook`).
Then start Jupyter from the respective example folder so the notebook can find its inputs.
