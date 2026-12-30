ONESHELL:
.SHELL := /bin/bash
.PHONY: apply apply-unguarded output refresh apply plan prep destroy consolidate-1 consolidate-2 consolidate-3 storage-disks storage-move storage-retire-nas wazuh-passwords
BOLD=$(shell tput bold)
RED=$(shell tput setaf 1)
GREEN=$(shell tput setaf 2)
YELLOW=$(shell tput setaf 3)
RESET=$(shell tput sgr0)

ACCOUNT?=homelab
REGION?=ap-southeast-2
VARS="vars/$(ACCOUNT).tfvars"
BACKEND="backend/$(ACCOUNT).backend"

export TF_VAR_account=$(ACCOUNT)
export TF_VAR_aws_region=$(REGION)

help:
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-30s\033[0m %s\n", $$1, $$2}'

set-env:
	@if [ ! -z $${ERROR} ] && [ $${ERROR} -eq 1 ]; then \
		echo "$(BOLD)Example usage: \`remake plan\`$(RESET)"; \
		exit 1; \
	 fi

prep: set-env ## Prepare a new workspace (environment) if needed, configure the tfstate backend, update any modules, and switch to the workspace
	@echo "$(BOLD)Configuring the Terraform backend$(RESET)"
	@echo "$(YELLOW)Backend Config Bucket:    zetech.terraform-state.$(ACCOUNT)$(RESET)"
	@rm -f .terraform/terraform.tfstate
	@rm -f .terraform/environment
	@terraform init \
		-force-copy \
		-input=false \
		-get=true \
		-upgrade \
		-reconfigure \
		-backend-config="$(BACKEND)"

refresh: prep ## Show what terraform thinks it will do
	@terraform refresh \
		-lock=true \
		-input=false \
		-var-file="$(VARS)"

plan: prep ## Show what terraform thinks it will do
	@terraform plan \
		-lock=true \
		-input=false \
		-refresh=true \
		-var-file="$(VARS)"

plan-out: prep ## Show what terraform thinks it will do
	@terraform plan \
		-lock=true \
		-input=false \
		-refresh=true \
		-var-file="$(VARS)" \
		-out=tfplan

# Plans, checks what talos_machine does to each node (at most one node
# upgraded, cluster healthy first), then applies that plan.
# See docs/talos-terraform.md.
apply: prep ## Plan, check Talos node reboots (one node at a time), then apply. TALOS_NODE=<node> for one node only
	@TALOS_NODE="$(TALOS_NODE)" ../scripts/talos/apply.sh

apply-unguarded: prep ## Plain terraform apply without the Talos node checks (emergencies only)
	@terraform apply \
		-lock=true \
		-input=false \
		-var-file="$(VARS)" \
		-refresh=true

ci-apply: prep ## Have terraform do the things. This will apply the changes.
	@terraform apply \
		-input=false \
		-refresh=true \
		-lock=true \
		-auto-approve \
		-input=false \
		tfplan

destroy: prep
	@terraform destroy \
		-lock=true \
		-input=false \
		-var-file="$(VARS)" \
		-refresh=true

encrypt:
	sops --encrypt secrets/$(ACCOUNT).yaml > secrets/$(ACCOUNT).enc.yaml

decrypt:
	sops --decrypt secrets/$(ACCOUNT).enc.yaml > secrets/$(ACCOUNT).yaml

output: prep ## Export the output values in a json file
	mkdir -p outputs/${ACCOUNT}
	@terraform output -raw talosconfig > outputs/${ACCOUNT}/talosconfig
	@terraform output -raw kubeconfig > outputs/${ACCOUNT}/kubeconfig

	@echo "$(BOLD)Kubectl examples:$(RESET)"
	@echo "$(GREEN)kubectl --kubeconfig=outputs/${ACCOUNT}/kubeconfig get nodes$(RESET)"
	@echo "$(BOLD)talosctl examples:$(RESET)"
	@echo "$(GREEN)talosctl --talosconfig=outputs/${ACCOUNT}/talosconfig config info$(RESET)"
	@echo "$(BOLD)octant examples:$(RESET)"
	@echo "$(GREEN)KUBECONFIG=outputs/${ACCOUNT}/kubeconfig octant$(RESET)"

# Talos consolidation (docs/talos-consolidation.md), one server per target, in order.
consolidate-1: prep ## Consolidation phase 1: hp-z-server-b (retire master-02)
	@../scripts/consolidate/1-hp-z-server-b.sh

consolidate-2: prep ## Consolidation phase 2: hp-z-server-a (promote worker-02, retire master-01)
	@../scripts/consolidate/2-hp-z-server-a.sh

consolidate-3: prep ## Consolidation phase 3: hp-gpu (retire worker-01, promote worker-00, retire master-00)
	@../scripts/consolidate/3-hp-gpu.sh

# Mayastor off the NAS onto local disks (docs/storage-local-disks.md).
NODES?=talos-worker-00 talos-worker-02
storage-disks: prep ## Attach the new local Mayastor disk (scsi2) live: make storage-disks NODES="talos-worker-00 talos-worker-02"
	@../scripts/storage/storage.sh disks $(NODES)

storage-move: prep ## Move one node's Mayastor data from the NAS pool to its local pool: make storage-move NODE=talos-worker-00
	@../scripts/storage/storage.sh move $(NODE)

storage-retire-nas: prep ## After retireNasPools is merged: detach and delete the NAS pool disks
	@../scripts/storage/storage.sh retire-nas

# Wazuh: replace the chart-default passwords in SOPS (docs/wazuh.md).
wazuh-passwords: ## Put random Wazuh passwords + hashes into the SOPS file (FORCE=1 to rotate)
	@FORCE="$(FORCE)" ../scripts/wazuh/set-passwords.sh
