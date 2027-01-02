# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""AWS CLI patching module for sanitizing file access exceptions."""

import awscli.argprocess
import awscli.customizations.arguments
import awscli.customizations.ecs.deploy
import awscli.customizations.eks.update_kubeconfig
import awscli.paramfile
from .errors import sanitized_exceptions
from .file_system_controls import validate_file_path


# Patch AWS CLI functions that call os.path.expandvars under the hood when
# processing file path arguments.
awscli.argprocess.unpack_scalar_cli_arg = sanitized_exceptions(
    awscli.argprocess.unpack_scalar_cli_arg
)
awscli.customizations.arguments.resolve_given_outfile_path = sanitized_exceptions(
    awscli.customizations.arguments.resolve_given_outfile_path
)
awscli.paramfile.get_file = sanitized_exceptions(awscli.paramfile.get_file)
awscli.customizations.ecs.deploy.ECSDeploy._get_file_contents = sanitized_exceptions(
    awscli.customizations.ecs.deploy.ECSDeploy._get_file_contents
)


# Patch KubeconfigSelector.choose_kubeconfig to validate every candidate path before any
# of them is read. The chosen path is also the one written back, so this covers
# both the read (e.g. --dry-run prints the loaded file) and the write.
_original_choose_kubeconfig = (
    awscli.customizations.eks.update_kubeconfig.KubeconfigSelector.choose_kubeconfig
)


@sanitized_exceptions
def _validated_choose_kubeconfig(self, cluster_name):
    """Validate all kubeconfig paths, then delegate to the original selector."""
    for path in self._paths:
        validate_file_path(path)
    return _original_choose_kubeconfig(self, cluster_name)


awscli.customizations.eks.update_kubeconfig.KubeconfigSelector.choose_kubeconfig = (
    _validated_choose_kubeconfig
)
