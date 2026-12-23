from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

###############################################################################
# Copyright 2026 Splunk Inc.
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
###############################################################################

DOCUMENTATION = r'''
    name: splunk-platform-automator
    plugin_type: inventory
    short_description: Returns Ansible inventory from Splunk Platform Automator config file
    description: Returns Ansible inventory from Splunk Platform Automator config file
    options:
        plugin:
            description: Name of the plugin
            required: true
            choices: ['splunk-platform-automator']
'''

from ansible.plugins.inventory import BaseInventoryPlugin
from ansible.errors import AnsibleError, AnsibleParserError
import yaml
import re
import glob
import os
from pathlib import Path
from collections import abc

# Schema validation (required: pydantic must be installed; see requirements.txt)
import sys
plugin_dir = os.path.dirname(os.path.abspath(__file__))
if plugin_dir not in sys.path:
    sys.path.insert(0, plugin_dir)
try:
    from schema import (
        validate_config,
        ConfigValidationError,
        AllowedRole,
        SPLUNK_SOFTWARE_ROLES,
    )
except ImportError as e:
    raise ImportError(
        "Schema validation requires pydantic. Install with: pip install pydantic>=2.4.0. "
        "See requirements.txt. Error: %s" % e
    ) from e


# Secret resolution (vault / env)
try:
    from secret_resolver import load_config_with_secrets, unresolved_env_message
except ImportError:
    load_config_with_secrets = None
    unresolved_env_message = None

try:
    from spa_paths import resolve_shared_data_dir, resolve_spa_paths
except ImportError:
    resolve_spa_paths = None
    resolve_shared_data_dir = None

try:
    from spa.preflight import missing_archive_reason, splunk_archive_paths
except ImportError:
    missing_archive_reason = None
    splunk_archive_paths = None

try:
    from spa.cup import cup_env_name as resolve_cup_env_name
    from spa.cup import cup_hostvars as resolve_cup_hostvars
except ImportError:
    resolve_cup_env_name = None
    resolve_cup_hostvars = None

_OS_MASK_KEYS = (
    "set_hostname",
    "update_hosts_file",
    "disable_selinux",
    "disable_apparmor",
    "splunk_user_create",
    "splunk_group_create",
)
_HOST_VAR_SKIP = (
    "name", "list", "iter", "splunk_env", "roles", "virtualbox", "external",
    "idxcluster", "shcluster", "hec", "site", "cname", "cup",
)


def hec_vars_from_config(configfiles):
    """splunk_hec list as a dict keyed by hec_name. Absent or empty list is {}."""
    rows = configfiles.get("splunk_hec") if isinstance(configfiles, dict) else None
    if not isinstance(rows, list):
        return {}
    published = {}
    for row in rows:
        if isinstance(row, dict) and row.get("hec_name"):
            published[row["hec_name"]] = row
    return published


def _host_is_external(host, config=None):
    """Host ``external:`` block, or every host when the env is external-only."""
    if not isinstance(host, dict):
        return False
    if "external" in host:
        return True
    if not isinstance(config, dict) or "external" not in config or "virtualbox" in config:
        return False
    terraform = config.get("terraform") or {}
    if isinstance(terraform, dict) and any(isinstance(value, dict) for value in terraform.values()):
        return False
    value = config.get("external")
    return value is None or isinstance(value, dict)


def external_os_mask(host, config=None):
    """OS flags forced off for an external host, unless that host sets the key."""
    if not _host_is_external(host, config):
        return {}
    own = host.get("os") if isinstance(host.get("os"), dict) else {}
    return {key: False for key in _OS_MASK_KEYS if key not in own}


def _connection_address(host):
    if not isinstance(host, dict):
        return None
    if host.get("ansible_host"):
        return host.get("ansible_host")
    custom = host.get("custom") if isinstance(host.get("custom"), dict) else {}
    if custom.get("ansible_host"):
        return custom.get("ansible_host")
    return host.get("ip_addr")


def resolve_spa_extra_disks(host, config=None):
    """Host terraform.aws additional_volumes, else global AWS, else CCM volumes, else VirtualBox.

    AWS host or global additional_volumes still wins. CCM publishes
    ccm.ebs_storage.volumes in count order. VirtualBox publishes host
    virtualbox.additional_disks, else the global list. Do not publish the
    whole ccm or virtualbox block; per-host virtualbox stays in _HOST_VAR_SKIP.
    """
    host = host if isinstance(host, dict) else {}
    config = config if isinstance(config, dict) else {}
    host_aws = ((host.get("terraform") or {}) if isinstance(host.get("terraform"), dict) else {}).get("aws") or {}
    if isinstance(host_aws, dict) and "additional_volumes" in host_aws:
        volumes = host_aws.get("additional_volumes")
        return list(volumes) if isinstance(volumes, list) else []
    global_aws = ((config.get("terraform") or {}) if isinstance(config.get("terraform"), dict) else {}).get("aws") or {}
    volumes = global_aws.get("additional_volumes") if isinstance(global_aws, dict) else None
    if isinstance(volumes, list):
        return list(volumes)
    ebs = ((config.get("ccm") or {}) if isinstance(config.get("ccm"), dict) else {}).get("ebs_storage") or {}
    ccm_volumes = ebs.get("volumes") if isinstance(ebs, dict) else None
    if isinstance(ccm_volumes, list):
        return list(ccm_volumes)
    host_vbox = host.get("virtualbox") if isinstance(host.get("virtualbox"), dict) else {}
    if isinstance(host_vbox, dict) and "additional_disks" in host_vbox:
        disks = host_vbox.get("additional_disks")
        return list(disks) if isinstance(disks, list) else []
    global_vbox = config.get("virtualbox") if isinstance(config.get("virtualbox"), dict) else {}
    disks = global_vbox.get("additional_disks") if isinstance(global_vbox, dict) else None
    return list(disks) if isinstance(disks, list) else []


def publish_host_vars(inventory, hostname, splunkhost, all_vars=None, config=None, env_dir=None):
    """Publish connection and OS variables. First-class ansible_host wins."""
    all_vars = all_vars or {}
    for key, value in external_os_mask(splunkhost, config).items():
        inventory.set_variable(hostname, key, value)
    for key, val in splunkhost.items():
        if key in _HOST_VAR_SKIP:
            continue
        if key in ("os", "custom"):
            for section_key, section_val in (splunkhost.get(key) or {}).items():
                all_group_val = all_vars.get(section_key)
                if isinstance(all_group_val, list) and isinstance(section_val, list):
                    section_val = list(dict.fromkeys(all_group_val + section_val))
                inventory.set_variable(hostname, section_key, section_val)
        else:
            inventory.set_variable(hostname, key, val)
    address = _connection_address(splunkhost)
    if address:
        inventory.set_variable(hostname, "ansible_host", address)
    if splunkhost.get("hec"):
        inventory.set_variable(hostname, "splunk_hec_name", splunkhost["hec"])
    if resolve_cup_hostvars is not None:
        env_name = resolve_cup_env_name(env_dir) if env_dir else None
        for key, value in resolve_cup_hostvars(config or {}, splunkhost, env_name).items():
            inventory.set_variable(hostname, key, value)
    inventory.set_variable(hostname, "spa_extra_disks", resolve_spa_extra_disks(splunkhost, config))


class InventoryModule(BaseInventoryPlugin):
    NAME = 'splunk-platform-automator'

    def verify_file(self, path):
        '''Return true/false if this is possibly a valid file for this plugin to consume'''
        valid = False
        if super(InventoryModule, self).verify_file(path):
            # base class verifies that file exists and is readable by current user
            if path.endswith(('splunk_config.yml',
                              'splunk-platform-automator_inventory.yml',
                              'splunk-platform-automator_inventory.yaml')):
                valid = True
        return valid

    def _merge_dict(self, dict1, dict2, add_new=True):
        '''Recursively merge two dictionaries and return the merged one
        Also add new keys, if any and add_new=True'''
        merged_dict = dict1.copy()
        if not add_new:
            dict2 = {
                key: dict2[key]
                for key in set(merged_dict).intersection(set(dict2))
            }

        for key, value in dict2.items():
            if isinstance(merged_dict.get(key), dict) and isinstance(value, abc.Mapping):
                merged_dict[key] = self._merge_dict(merged_dict[key], value, add_new=add_new)
            else:
                merged_dict[key] = value

        return merged_dict

    def _is_defaultish_dir(self, configured, env_var):
        '''True when config uses the built-in default (let spa_paths / .spa.yml win).'''
        if not configured:
            return True
        value = str(configured).strip()
        if '{{' in value:
            return True
        defaults = {
            'SPA_SOFTWARE_DIR': ('../Software', 'Software'),
            'SPA_BASECONFIG_DIR': ('../baseconfigs', 'baseconfigs'),
            'SPA_APPS_DIR': ('../apps', 'apps'),
        }
        return value in defaults.get(env_var, ())

    def _resolve_override_dir(self, base_dir, configured, env_var):
        '''Resolve Software/baseconfig/apps: env, then config override, then spa_paths.'''
        paths = getattr(self, 'spa_paths', None)
        defaultish = self._is_defaultish_dir(configured, env_var)
        if resolve_shared_data_dir is not None and paths is not None:
            if defaultish and env_var == 'SPA_SOFTWARE_DIR':
                return str(paths.software_dir)
            if defaultish and env_var == 'SPA_BASECONFIG_DIR':
                return str(paths.baseconfig_dir)
            if defaultish and env_var == 'SPA_APPS_DIR':
                return str(paths.apps_dir)
            if env_var == 'SPA_APPS_DIR':
                home_leaf = 'apps'
                default_rel = '../apps'
            elif env_var == 'SPA_BASECONFIG_DIR':
                home_leaf = 'baseconfigs'
                default_rel = '../baseconfigs'
            else:
                home_leaf = 'Software'
                default_rel = '../Software'
            return str(resolve_shared_data_dir(
                paths.spa_home,
                paths.spa_env_dir,
                configured=configured or default_rel,
                env_var=env_var,
                home_leaf=home_leaf,
            ))
        override = os.environ.get(env_var, '').strip()
        rel = override or configured
        if os.path.isabs(rel):
            return rel
        return os.path.normpath(os.path.join(base_dir, rel))

    def _ensure_splunk_auth_dir(self, lab_dir):
        '''Publish absolute env/auth. Relative ../auth is from lab/ansible, not SPA_HOME.'''
        configured_auth_dir = self.groups['all']['splunk_auth_dir']
        splunk_auth_dir = os.path.normpath(
            os.path.join(lab_dir, "ansible", configured_auth_dir)
        )
        self.groups['all']['splunk_auth_dir'] = splunk_auth_dir
        share = self.groups['all'].get('splunk_secret_share') or {}
        share_splunk = share.get('splunk') == True
        share_uf = share.get('splunkforwarder') == True
        if share_splunk or share_uf:
            if not os.path.isdir(splunk_auth_dir):
                try:
                    os.mkdir(splunk_auth_dir)
                except Exception as e:
                    raise AnsibleParserError('Cannot create auth directory. Error: {}'.format(e))
        return splunk_auth_dir

    def _check_splunk_archive(self,arch_type,splunk_architecture,splunk_version,directory):
        '''Check if splunk version archive is available'''
        if splunk_archive_paths is None or missing_archive_reason is None:
            raise AnsibleParserError("Cannot import spa.preflight to check Splunk archives")
        check_arch = splunk_archive_paths(arch_type, splunk_version, splunk_architecture, directory)
        if len(check_arch) < 1:
            raise AnsibleParserError(
                missing_archive_reason(arch_type, splunk_version, splunk_architecture, directory)
            )

    def _check_requirements(self):
        '''Check if required python libraries are installed'''
        requirements = ['jmespath', 'lxml']
        missing = []
        for req in requirements:
            try:
                __import__(req)
            except ImportError:
                missing.append(req)
        
        if missing:
            raise AnsibleParserError("Missing required python libraries: {}. Please run 'pip install -r requirements.txt' to install them.".format(", ".join(missing)))

    def _init_inventory(self):
        # Lab inventory (SPA_ENV_DIR/inventory). Clone-equal keeps today's layout.
        inventory_dir = str(self.spa_paths.inventory_dir)

        if not os.path.isdir(inventory_dir):
            try:
                os.makedirs(inventory_dir, exist_ok=True)
            except Exception as e:
                raise AnsibleParserError('Cannot create inventory directory. Error: {}'.format(e))
        if not os.path.exists(os.path.join(inventory_dir, "hosts")):
            try:
                with open(os.path.join(inventory_dir, "hosts"), 'w') as f:
                    f.write('')
            except Exception as e:
                raise AnsibleParserError('Cannot create inventory/hosts file. Error: {}'.format(e))

    def _set_virtualization(self, resolved_config):
        '''Set virtualization type based on the definition in the config (resolved dict).'''
        setattr(self, 'virtualization', None)
        supported_virtualizations = ['virtualbox']
        for virtualization in supported_virtualizations:
            if resolved_config and virtualization in resolved_config:
                setattr(self, 'virtualization', virtualization)

    def _populate_defaults(self):
        '''Read all the default values from $SPA_HOME/defaults'''
        defaults = {}
        defaults_glob = os.path.join(str(self.spa_paths.spa_home), "defaults", "*.yml")
        for file in glob.glob(defaults_glob):
            with open(file,"r") as configfile:
              file_content = yaml.load(configfile, Loader=yaml.FullLoader)
            stanza=Path(file).resolve().stem
            if not isinstance(file_content, dict) or stanza not in file_content:
                continue
            defaults[stanza] = file_content[stanza]
        setattr(self, 'defaults', defaults)

    def _publish_spa_paths(self):
        '''Expose resolved roots to playbooks (terraform state, inventory, config).'''
        paths = self.spa_paths
        self.inventory.set_variable('all', 'spa_home', str(paths.spa_home))
        self.inventory.set_variable('all', 'spa_env_dir', str(paths.spa_env_dir))
        self.inventory.set_variable('all', 'spa_config_file', str(paths.config_file))
        self.inventory.set_variable('all', 'spa_inventory_dir', str(paths.inventory_dir))
        self.inventory.set_variable('all', 'spa_terraform_modules_dir', str(paths.terraform_modules_dir))
        self.inventory.set_variable('all', 'spa_terraform_state_dir', str(paths.terraform_state_dir))
        self.inventory.set_variable('all', 'spa_roots_differ', paths.roots_differ)
        self.inventory.set_variable('all', 'spa_software_dir', str(paths.software_dir))
        self.inventory.set_variable('all', 'spa_baseconfig_dir', str(paths.baseconfig_dir))
        self.inventory.set_variable('all', 'spa_apps_dir', str(paths.apps_dir))

    def _populate_groupvars(self, vardict, groupname):
        '''adds all the variables from a dictionary to the given group'''
        #print("Groupname: %s, Dict: %s" % (groupname, vardict))
        if groupname != "all":
            self.inventory.add_group(groupname)
        for var in vardict:
            #print("Adding var: ", var)
            self.inventory.set_variable(groupname, var, vardict[var])

    def _add_role_groups(self, roles):
        """Create role_* groups and the splunk_software union of Splunk software roles."""
        allowed_roles = [r.value for r in AllowedRole]
        for role in allowed_roles:
            members = roles.get(role) or []
            if not members:
                continue
            groupname = "role_" + role
            self.inventory.add_group(groupname)
            for hostname in members:
                self.inventory.add_host(host=hostname, group=groupname)
        self.inventory.add_group("splunk_software")
        seen = set()
        for role in SPLUNK_SOFTWARE_ROLES:
            for hostname in roles.get(role) or []:
                if hostname in seen:
                    continue
                seen.add(hostname)
                self.inventory.add_host(host=hostname, group="splunk_software")

    def _populate(self):
        '''Populates the inventory with the hosts and groups and all the settings'''
        # Deal with the settings for the all group
        setattr(self, 'groups', {'all': {}})
        for section in ['general', 'custom', 'os', 'splunk_dirs', 'splunk_apps', 'splunk_systemd', 'splunk_defaults']:
            if section not in self.defaults:
                self.defaults[section] = {}
            #print("Defaults[%s]: " % section, self.defaults[section])
            if isinstance(self.configfiles.get(section), dict):
                #print("Configfile[%s]: " % section, self.configfiles[section])
                merged_section=self._merge_dict(self.defaults[section],self.configfiles[section])
                #print("Merged: ", merged)
            else:
                merged_section = self.defaults[section]

            # Note: general section and splunk_defaults validation is now handled by schema.py

            # Enable time sync workaround for virtualbox 
            if section == 'os' and self.virtualization == 'virtualbox':
                merged_section['enable_time_sync_cron'] = True

            #TODO: maybe self.groups is not needed, can do populate directly
            self.groups['all'].update(merged_section)

        # Handle splunk_app_deployment as a nested dictionary (do NOT flatten)
        if isinstance(self.configfiles.get('splunk_app_deployment'), dict):
            self.groups['all']['splunk_app_deployment'] = self.configfiles['splunk_app_deployment']

        # Config-file overrides for Software / baseconfig / local apps.
        # Default relative values yield to spa_paths (.spa.yml / env / discovery).
        # A custom path in splunk_config.yml still wins over .spa.yml (env still wins over both).
        lab_dir = str(self.spa_paths.spa_env_dir)
        app_dep = self.groups['all'].get('splunk_app_deployment')
        if isinstance(app_dep, dict):
            configured_apps = app_dep.get('local_app_repo_path')
            if configured_apps and not self._is_defaultish_dir(configured_apps, 'SPA_APPS_DIR'):
                app_dep['local_app_repo_path'] = self._resolve_override_dir(
                    lab_dir, configured_apps, 'SPA_APPS_DIR'
                )

        # Check Base Config App availability
        # SPA_BASECONFIG_DIR overrides configured paths (local/CI tests).
        # Relative ../baseconfigs is a sibling of the lab (SPA_ENV_DIR), not the prefix.
        splunk_baseconfig_dir = self._resolve_override_dir(
            lab_dir, self.groups['all']['splunk_baseconfig_dir'], 'SPA_BASECONFIG_DIR'
        )
        check_base = glob.glob(os.path.join(splunk_baseconfig_dir, "*/org_s2_indexer_indexes"))
        check_cluster = glob.glob(os.path.join(splunk_baseconfig_dir, "*/org_cluster_manager_base"))
        if len(check_base) < 1 or len(check_cluster) < 1:
            lab_bc = os.path.normpath(os.path.join(lab_dir, '..', 'baseconfigs'))
            home_bc = os.path.normpath(os.path.join(str(self.spa_paths.spa_home), '..', 'baseconfigs'))
            raise AnsibleParserError(
                "Error: Cannot find the latest Splunk baseconfig apps mentioned in the README.md. "
                "Looked in %s. Place them next to the lab (%s) or next to SPA_HOME (%s), "
                "or set SPA_BASECONFIG_DIR / --baseconfig-dir (default ../baseconfigs)."
                % (splunk_baseconfig_dir, lab_bc, home_bc)
            )

        # Create auth dir if not existing (lab/auth when ../auth; clone-equal unchanged)
        self._ensure_splunk_auth_dir(lab_dir)

        # Set timezone to my own one, if nothing is specified
        if 'time_zone' not in self.groups['all']:
            if os.path.islink('/etc/localtime'):
                p = re.compile('.*/zoneinfo/')
                link_dest = os.readlink('/etc/localtime')
                time_zone = p.sub('', link_dest) 
                self.groups['all']['time_zone'] = time_zone

        self.groups['all']['splunk_hec'] = hec_vars_from_config(self.configfiles)

        # Populate the variables for all hosts
        self._populate_groupvars(self.groups['all'], 'all')

        # Deal with the environments specific settings
        setattr(self, 'environments', {})
        setattr(self, 'clusters', {'idxcluster':[],'shcluster':[]})
        if isinstance(self.configfiles.get('splunk_environments'), list):
            for splunk_env in self.configfiles.get('splunk_environments'):
                try:
                    groupname = "splunk_env_" + splunk_env['splunk_env_name']
                    self._populate_groupvars(splunk_env, groupname)
                    self.environments[splunk_env['splunk_env_name']] = {}
                    self.environments[splunk_env['splunk_env_name']]['splunk_defaults'] = self._merge_dict(self.groups['all'],splunk_env)
                except Exception as e:
                    raise AnsibleParserError('Cannot populate settings for environment. Variable {} not found'.format(e))
        else:
            # Otherwise create the default splunk_env group
            try:
                default_splunk_env = "splunk_env_" + self.groups['all']['splunk_env_name']
                self.inventory.add_group(default_splunk_env)
                self.environments[self.groups['all']['splunk_env_name']] = {}
                self.environments[self.groups['all']['splunk_env_name']]['splunk_defaults'] = self.groups['all']
            except Exception as e:
                raise AnsibleParserError('Error: {}'.format(e))

        # Read in Indexer Cluster config
        if isinstance(self.configfiles.get('splunk_idxclusters'), list):
            for idxcluster in self.configfiles.get('splunk_idxclusters'):
                try:
                    groupname = "idxcluster_" + idxcluster['idxc_name']
                    #TODO: Add variable checks
                    self._populate_groupvars(idxcluster, groupname)
                    self.clusters['idxcluster'].append(idxcluster['idxc_name'])
                except Exception as e:
                    raise AnsibleParserError('Cannot populate settings for idxcluster. Error: {}'.format(e))
        
        # Read in Search Head Cluster config
        if isinstance(self.configfiles.get('splunk_shclusters'), list):
            for shcluster in self.configfiles.get('splunk_shclusters'):
                try:
                    groupname = "shcluster_" + shcluster['shc_name']
                    #TODO: Add variable checks
                    self._populate_groupvars(shcluster, groupname)
                    self.clusters['shcluster'].append(shcluster['shc_name'])
                except Exception as e:
                    raise AnsibleParserError('Cannot populate settings for shcluster. Error: {}'.format(e))

        #TODO: Verify volume definitions in splunk_indexer_volumes. If other names in homePath coldPath are used. Remove primary from the settings
        
        # Get allowed roles from schema (used for creating role groups)
        allowed_roles = [r.value for r in AllowedRole]

        # Creating some data structure for collecting information later on
        for environment in self.environments:
            for topic in ['output','search_peer']:   
                self.environments[environment][topic] = {}
        setattr(self, 'indexer_clusters', {})
        setattr(self, 'search_head_clusters', {})
        setattr(self, 'versions', {})
        roles = {}
        for role in allowed_roles:
            roles[role] = []

        #TODO: Check splunk_defaults and other sections for syntax errors
        # License file <-> license_manager pairing is enforced in schema.py validators
        #TODO: Check volume definitions, if they are matching both sections

        # Going through the hosts and parse the settings
        for splunkhost in self.configfiles['splunk_hosts']:
            hostnames = []
            if  'name' in splunkhost:
                hostnames.append(splunkhost['name'])

            elif  'list' in splunkhost:
                hostnames = splunkhost['list']

            elif  'iter' in splunkhost:
                iteration = splunkhost['iter']['numbers']
                start, end = iteration.split('..', 1)
                width = len(end)
                for hostnum in range(int(start), int(end)+1):
                    hostname = str(hostnum).zfill(width)
                    if 'prefix' in  splunkhost['iter']:
                        hostname =  splunkhost['iter']['prefix'] + hostname
                    if 'postfix' in  splunkhost['iter']:
                        hostname =  hostname + splunkhost['iter']['postfix']
                    hostnames.append(hostname)

            for hostname in hostnames:
                self.inventory.add_host(host=hostname)

                # Add host to splunk_env
                try:
                    if 'splunk_env' in splunkhost and splunkhost['splunk_env'] != self.groups['all']['splunk_env_name']:
                        splunk_env =  splunkhost['splunk_env']
                    else:
                        splunk_env = self.groups['all']['splunk_env_name']
                    self.inventory.add_host(host=hostname, group="splunk_env_" + splunk_env)
                except Exception as e:
                    raise AnsibleParserError("Cannot add host %s to splunk_env %s. Error: %s" % (hostname, splunkhost['splunk_env'], e))
                # This is currently hardcoded to all. I may add selection settings in the future.
                splunk_outputs = self.groups['all']['splunk_outputs']
                if splunk_outputs not in self.environments[splunk_env]['output']:
                    self.environments[splunk_env]['output'][splunk_outputs] = {'targets':{}, 'hosts':[]}

                splunk_search_peers = self.groups['all']['splunk_search_peers']
                if splunk_search_peers not in self.environments[splunk_env]['search_peer']:
                    self.environments[splunk_env]['search_peer'][splunk_search_peers] = {'targets':{}, 'hosts':[]}

                # Work through the given roles (validation handled by schema.py)
                for role in splunkhost.get("roles") or []:
                    if role not in SPLUNK_SOFTWARE_ROLES:
                        roles[role].append(hostname)
                        continue
                    # Check license file exists for license_manager role (runtime filesystem check)
                    # Note: The required splunk_license_file variable check is handled by schema.py
                    if role == "license_manager":
                        license_list = []
                        license_file_value = self.environments[splunk_env]['splunk_defaults'].get('splunk_license_file')
                        if license_file_value:
                            if isinstance(license_file_value, list):
                                license_list = license_file_value
                            else:
                                license_list.append(license_file_value)
                            for license_file_name in license_list:
                                software_dir = self._resolve_override_dir(
                                    lab_dir,
                                    self.environments[splunk_env]['splunk_defaults']['splunk_software_dir'],
                                    'SPA_SOFTWARE_DIR',
                                )
                                license_file = os.path.join(software_dir, license_file_name)
                                if not os.path.isfile(license_file):
                                    raise AnsibleParserError("Error: Cannot read license file %s" % license_file)

                    # Note: cluster_manager + idxcluster validation is handled by schema.py
                    
                    # Build the indexer_cluster lists with their sites
                    if role in ['indexer','cluster_manager'] and 'idxcluster' in splunkhost:
                        if splunkhost['idxcluster'] not in self.indexer_clusters:
                            self.indexer_clusters[splunkhost['idxcluster']] = {'hosts': []}
                        
                        if role == 'indexer':
                            self.indexer_clusters[splunkhost['idxcluster']]['hosts'].append(hostname)

                            if 'site' in splunkhost:
                                if 'sites' not in self.indexer_clusters[splunkhost['idxcluster']]:
                                    self.indexer_clusters[splunkhost['idxcluster']].update({'sites': []})
                                if splunkhost['site'] not in self.indexer_clusters[splunkhost['idxcluster']]['sites']:
                                    self.indexer_clusters[splunkhost['idxcluster']]['sites'].append(splunkhost['site'])
                                    self.inventory.add_group("idxcluster_" + splunkhost['idxcluster'] + "_" + splunkhost['site'])
                                self.inventory.add_host(host=hostname, group="idxcluster_" + splunkhost['idxcluster'] + "_" + splunkhost['site'])

                        self.inventory.add_host(host=hostname, group="idxcluster_" + splunkhost['idxcluster'])
                    
                    # Build the outputs list (all the hosts getting an outputs.conf)
                    if role in ['indexer','heavy_forwarder']:
                        if role =='indexer' and 'idxcluster' in splunkhost:
                            if 'idxcluster' not in self.environments[splunk_env]['output'][splunk_outputs]['targets']:
                                self.environments[splunk_env]['output'][splunk_outputs]['targets']['idxcluster'] = {}
                            if splunkhost['idxcluster'] not in self.environments[splunk_env]['output'][splunk_outputs]['targets']['idxcluster']:
                                self.environments[splunk_env]['output'][splunk_outputs]['targets']['idxcluster'][splunkhost['idxcluster']] = []
                            self.environments[splunk_env]['output'][splunk_outputs]['targets']['idxcluster'][splunkhost['idxcluster']].append(hostname)
                        else:
                            if role not in self.environments[splunk_env]['output'][splunk_outputs]['targets']:
                                self.environments[splunk_env]['output'][splunk_outputs]['targets'][role] = []
                            self.environments[splunk_env]['output'][splunk_outputs]['targets'][role].append(hostname)

                    if role != 'indexer':
                        if hostname not in self.environments[splunk_env]['output'][splunk_outputs]['hosts']:
                            self.environments[splunk_env]['output'][splunk_outputs]['hosts'].append(hostname)

                    # List of search endpoints (indexers or cluster_managers)
                    if role in ['indexer','cluster_manager']:
                        if role == 'cluster_manager' and 'idxcluster' in splunkhost:
                            if 'idxcluster' not in self.environments[splunk_env]['search_peer'][splunk_search_peers]['targets']:
                                self.environments[splunk_env]['search_peer'][splunk_search_peers]['targets']['idxcluster'] = {splunkhost['idxcluster']: hostname}
                            else:
                                self.environments[splunk_env]['search_peer'][splunk_search_peers]['targets']['idxcluster'].update({splunkhost['idxcluster']: hostname})
                        elif role == 'indexer' and 'idxcluster' not in splunkhost:
                            if role not in self.environments[splunk_env]['search_peer'][splunk_search_peers]['targets']:
                                self.environments[splunk_env]['search_peer'][splunk_search_peers]['targets'] = {role: []}
                            self.environments[splunk_env]['search_peer'][splunk_search_peers]['targets'][role].append(hostname)
                    
                    # List of hosts running search against indexers (search_heads)
                    if role in ['search_head','monitoring_console']:
                        if hostname not in self.environments[splunk_env]['search_peer'][splunk_search_peers]['hosts']:
                            self.environments[splunk_env]['search_peer'][splunk_search_peers]['hosts'].append(hostname)

                    # Build the search_head_clusters lists with their sites
                    if role in ['search_head','deployer'] and 'shcluster' in splunkhost:
                        if splunkhost['shcluster'] not in self.search_head_clusters:
                            self.search_head_clusters[splunkhost['shcluster']] = {'hosts': []}
                            self.inventory.add_group("shcluster_" + splunkhost['shcluster'])

                        if role == 'search_head':
                            self.search_head_clusters[splunkhost['shcluster']]['hosts'].append(hostname)

                            if 'site' in splunkhost:
                                if 'sites' not in self.search_head_clusters[splunkhost['shcluster']]:
                                    self.search_head_clusters[splunkhost['shcluster']].update({'sites': []})
                                if splunkhost['site'] not in self.search_head_clusters[splunkhost['shcluster']]['sites']:
                                    self.search_head_clusters[splunkhost['shcluster']]['sites'].append(splunkhost['site'])
                                    self.inventory.add_group("shcluster_" + splunkhost['shcluster'] + "_" + splunkhost['site'])
                                self.inventory.add_host(host=hostname, group="shcluster_" + splunkhost['shcluster'] + "_" + splunkhost['site'])

                        self.inventory.add_host(host=hostname, group="shcluster_" + splunkhost['shcluster'])

                    # Collect all version and arch combinations for archive availability check later on
                    if 'splunk_version' in splunkhost:
                        splunk_version = splunkhost['splunk_version']
                    else:
                        splunk_version = self.environments[splunk_env]['splunk_defaults']['splunk_version']
                    if 'splunk_architecture' in splunkhost:
                        splunk_architecture = splunkhost['splunk_architecture']
                    elif 'splunk_architecture' in self.environments[splunk_env]['splunk_defaults']:
                        splunk_architecture = self.environments[splunk_env]['splunk_defaults']['splunk_architecture']
                    else:
                        splunk_architecture = 'amd64'
                    directory = self._resolve_override_dir(
                        lab_dir,
                        self.environments[splunk_env]['splunk_defaults']['splunk_software_dir'],
                        'SPA_SOFTWARE_DIR',
                    )
                    if role == 'universal_forwarder':
                        arch_type = 'splunkforwarder'
                    elif role == 'universal_forwarder_windows':
                        arch_type = 'windowsforwarder'
                    else:
                        arch_type = 'splunk'
                    self.versions = self._merge_dict(self.versions,{splunk_env: {arch_type+'_'+splunk_version+'_'+splunk_architecture: {'arch_type':arch_type,'splunk_version':splunk_version,'splunk_architecture':splunk_architecture}}})

                    # Add host to the roles list from where it will be added to role groups
                    roles[role].append(hostname)

                # Set site if available (validation handled by schema.py)
                if 'site' in splunkhost:
                    self.inventory.set_variable(hostname, 'site', splunkhost['site'])

                publish_host_vars(
                    self.inventory,
                    hostname,
                    splunkhost,
                    self.groups.get("all") or {},
                    self.configfiles,
                    env_dir=getattr(getattr(self, "spa_paths", None), "spa_env_dir", None),
                )

        # Check the archive availability for all versions needed
        for splunk_env, versions_combs in self.versions.items():
            #print("Checking Versions combs: %s in splunk_env %s" % (versions_combs, splunk_env))
            directory = self._resolve_override_dir(
                lab_dir,
                self.environments[splunk_env]['splunk_defaults']['splunk_software_dir'],
                'SPA_SOFTWARE_DIR',
            )
            for versions_comb, versions_values in versions_combs.items():
                arch_type = versions_values['arch_type']
                splunk_version = versions_values['splunk_version']
                splunk_architecture = versions_values['splunk_architecture']
                if arch_type != 'windowsforwarder':
                    download = (self.environments[splunk_env].get('splunk_defaults') or {}).get('splunk_download') or {}
                    product_key = 'splunk' if arch_type == 'splunk' else 'splunkforwarder'
                    if download.get(product_key):
                        continue
                self._check_splunk_archive(arch_type,splunk_architecture,splunk_version,directory)

        self._add_role_groups(roles)

        # Create output and search_peer groups
        for splunk_env, env_values in self.environments.items():
            for type, type_values in env_values.items():
                if type == 'splunk_defaults': continue
                for group, group_values in type_values.items():
                    groupname = type + "_" + splunk_env + "_" + group
                    vars = {}
                    vars['splunk_'+type+'_list'] = group_values['targets']
                    self._populate_groupvars(vars, groupname)
                    for host in group_values['hosts']:
                        self.inventory.add_host(host=host, group=groupname)

        # Add available_sites to the indexer clusters
        for idxcluster, cluster_values in self.indexer_clusters.items():
            if 'sites' in cluster_values:
                try:
                    groupname = "idxcluster_" + idxcluster
                    self.inventory.set_variable(groupname, 'idxc_available_sites', cluster_values['sites'])
                except Exception as e:
                    raise AnsibleParserError('Cannot add available sites to idxcluster. Error: {}'.format(e))

    def parse(self, inventory, loader, path, cache):
        '''Return dynamic inventory from source '''
        super(InventoryModule, self).parse(inventory, loader, path, cache)

        # Check for allowed Ansible versions (greater than 2.10.x)
        from ansible import __version__ as ansible_version
        try:
            major, minor = map(int, ansible_version.split('.')[:2])
            if major < 2 or (major == 2 and minor < 10):
                raise AnsibleParserError("Ansible version %s is not supported. Only versions 2.10.x or higher are working." % ansible_version)
        except ValueError:
            pass

        # Check for required python libraries
        self._check_requirements()

        if resolve_spa_paths is None:
            raise AnsibleParserError('Path resolver module (spa_paths) not found.')
        try:
            setattr(self, 'spa_paths', resolve_spa_paths())
        except Exception as e:
            raise AnsibleParserError('Failed to resolve SPA_HOME / SPA_ENV_DIR: %s' % e)

        # When roots differ, ansible.cfg would still list the clone config. Refuse
        # that file so a separate lab cannot pick up the checkout's splunk_config.yml.
        if self.spa_paths.roots_differ:
            clone_config = (self.spa_paths.spa_home / "config" / "splunk_config.yml").resolve()
            parsed = Path(path).resolve()
            if parsed == clone_config and parsed != self.spa_paths.config_file.resolve():
                raise AnsibleParserError(
                    "SPA_ENV_DIR (%s) differs from SPA_HOME. Refusing clone config %s. "
                    "Run through spa, set ANSIBLE_INVENTORY for this external command, or pass "
                    "-i %s." % (self.spa_paths.spa_env_dir, path, self.spa_paths.config_file)
                )

        # Load config with secret resolution (!vault) and build configfiles from it
        if load_config_with_secrets is None:
            raise AnsibleParserError('Secret resolver module (secret_resolver) not found.')
        try:
            resolved_config = load_config_with_secrets(path, resolve_secrets=True)
        except ValueError as e:
            raise AnsibleParserError('Secret resolution failed: %s' % e)

        # Validate configuration schema after resolution (so all values are plain strings).
        # Schema is required at import time, so validation always runs when the plugin runs.
        try:
            validate_config(resolved_config)
        except ConfigValidationError as e:
            hint = unresolved_env_message(load_config_with_secrets(path, resolve_secrets=False))
            raise AnsibleParserError("%s\n%s" % (e, hint) if hint else str(e))
        except Exception as e:
            raise AnsibleParserError(f"Failed to validate configuration: {e}")

        # Build configfiles from resolved config (single source of truth)
        required_sections = ['plugin', 'splunk_hosts']
        optional_sections = [
            'general', 'custom', 'os', 'splunk_dirs', 'splunk_defaults', 'splunk_environments',
            'splunk_apps', 'splunk_app_deployment', 'splunk_systemd', 'splunk_idxclusters', 'splunk_shclusters',
            'splunk_hec', 'virtualbox', 'terraform', 'ccm', 'cup'
        ]
        configfiles = {}
        for section in required_sections:
            if section not in resolved_config:
                raise AnsibleParserError("Required section '%s' missing in config." % section)
            configfiles[section] = resolved_config[section]
        for section in optional_sections:
            configfiles[section] = resolved_config.get(section)
        if "external" in resolved_config:
            configfiles["external"] = resolved_config.get("external")
        setattr(self, 'configfiles', configfiles)

        # Create empty inventory, to make other plugins happy
        self._init_inventory()
        # Set virtualization from resolved config (no file read)
        self._set_virtualization(resolved_config)

        # Call our internal helper to read in default values
        self._populate_defaults()
        # Call our internal helper to populate the dynamic inventory from the config file
        self._populate()
        self._publish_spa_paths()