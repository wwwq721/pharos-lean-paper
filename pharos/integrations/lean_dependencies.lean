namespace PharosDependencyExportV1

open Lean Elab Command Meta

private def kind (c : ConstantInfo) : String :=
  match c with
  | .thmInfo _ => "theorem"
  | .defnInfo _ => "definition"
  | .opaqueInfo _ => "opaque"
  | .axiomInfo _ => "axiom"
  | .inductInfo _ => "inductive"
  | .ctorInfo _ => "constructor"
  | .recInfo _ => "recursor"
  | .quotInfo _ => "quotient"

elab "#pharos_dependencies_v1 " mode:str rootText:str ownedText:str : command => do
  let root ← match Parser.runParserCategory (← getEnv) `term rootText.getString with
    | .ok stx => pure stx
    | .error error => throwError "Invalid Lean declaration name: {error}"
  unless root.isIdent do throwError "Expected one Lean declaration name"
  let payload ← liftTermElabM do
    let env ← getEnv
    let loadedArtifacts : Array String := #[] -- PHAROS_LOADED_ARTIFACTS
    let schemaVersion : Nat := 2 -- PHAROS_EXPORT_SCHEMA
    let ownedJson ← match Json.parse ownedText.getString with
      | .ok value => pure value
      | .error error => throwError "Invalid Pharos owned-module input: {error}"
    let owned ← match ownedJson.getArr? with
      | .ok value => pure value
      | .error error => throwError "Invalid Pharos owned-module array: {error}"
    let field (entry : Json) (key : String) : String :=
      (entry.getObjValAs? String key).toOption.getD ""
    let normalized (value : String) := value.replace "\\" "/"
    let loadedFiles : Std.HashSet String := loadedArtifacts.foldl
      (fun files path => files.insert (normalized path)) {}
    let rootName := root.getId
    let rootInfo ← getConstInfo rootName
    let rootHasProof := (← isProp rootInfo.type) && rootInfo.hasValue (allowOpaque := true)
    let statementDefinition := rootInfo.type == mkSort .zero && rootInfo.hasValue (allowOpaque := true)
    unless mode.getString == "declaration" || rootHasProof || (mode.getString == "statement" && statementDefinition) do
      if mode.getString == "statement" then
        throwError "Pharos statement root must be a proved proposition or a definition with type Prop; close proposition-family parameters explicitly with forall"
      else
        throwError "Pharos proof root must be a proposition with a proof value; a proposition definition or data declaration is not a proof"
    let rootTarget := if rootHasProof || mode.getString == "declaration" then
      rootInfo.type else rootInfo.value! (allowOpaque := true)
    let mut imports : Array Json := #[]
    let mut prefixes : Std.HashMap Name System.FilePath := {}
    for i in [:env.header.modules.size] do
      let imported := env.header.modules[i]!
      let moduleName := imported.module
      let modulePrefix := moduleName.getRoot
      let base ← match prefixes[modulePrefix]? with
        | some path => pure path
        | none => do
          let path ← (liftM (findOLean modulePrefix) : TermElabM System.FilePath)
          let some parent := path.parent | throwError "Missing import search directory for {modulePrefix}"
          pure parent
      prefixes := prefixes.insert modulePrefix base
      let file := modToFilePath base moduleName "olean"
      imports := imports.push <| Json.mkObj [
        ("module", toJson moduleName.toString), ("path", toJson file.toString),
        ("has_data", toJson imported.hasData), ("import_all", toJson imported.importAll),
        ("module_is_module", toJson (env.header.moduleData[i]?.any (·.isModule))),
        ("ir_loaded", toJson (loadedFiles.contains
          (normalized (file.withExtension "ir.sig").toString)))]
    let mut pending := #[rootName]
    let mut seen : NameSet := {}
    let mut nodes : Array Json := #[]
    let mut edges : Array Json := #[]
    let mut localCount := 0
    while !pending.isEmpty do
      let n := pending.back!
      pending := pending.pop
      if seen.contains n then continue
      seen := seen.insert n
      let c ← getConstInfo n
      let imported := env.isImportedConst n
      let moduleName := match env.getModuleIdxFor? n with
        | some i => env.header.moduleNames[i.toNat]!.toString
        | none => "<current-source>"
      let owner := owned.find? (fun entry => field entry "module" == moduleName)
      let isOwned ← match owner with
        | none => pure false
        | some entry => do
          let path ← (liftM (findOLean moduleName.toName) : TermElabM System.FilePath)
          pure (normalized path.toString == normalized (field entry "path"))
      let external := imported && !isOwned
      let prop ← isProp c.type
      let hasValue := c.hasValue (allowOpaque := true)
      let statement ← if external && n != rootName then pure "" else
        withOptions (fun o => (o.setBool `pp.proofs false).setBool `pp.fullNames true) do
          pure (← ppExpr (if n == rootName then rootTarget else c.type)).pretty
      let body ← if external || prop then pure "" else
        match c.value? (allowOpaque := true) with
        | none => pure ""
        | some value => withOptions (fun o => (o.setBool `pp.proofs false).setBool `pp.fullNames true) do
            pure (← ppExpr value).pretty
      let expanded ← if n == rootName then
          withOptions (fun o => (o.setBool `pp.proofs false).setBool `pp.fullNames true) do
            pure (← ppExpr (← whnf rootTarget)).pretty
        else pure ""
      nodes := nodes.push <| Json.mkObj [
        ("name", toJson n.toString), ("kind", toJson (kind c)),
        ("is_proposition", toJson prop), ("has_value", toJson hasValue),
        ("has_proof", toJson (prop && hasValue)),
        ("is_statement_definition", toJson (c.type == mkSort .zero && hasValue)),
        ("external", toJson external), ("imported", toJson imported),
        ("module", toJson moduleName),
        ("source", toJson (owner.map (field · "source") |>.getD "")),
        ("statement", toJson statement), ("expanded_statement", toJson expanded),
        ("definition_body", toJson body)]
      if external then continue
      localCount := localCount + 1
      if localCount > 5000 then throwError "Pharos dependency export exceeded 5000 local declarations"
      let typeRefs := c.type.getUsedConstants
      let bodyRefs := match c.value? (allowOpaque := true) with
        | some v => v.getUsedConstants
        | none => #[]
      for dep in typeRefs do
        edges := edges.push <| Json.mkObj [
          ("source", toJson dep.toString), ("target", toJson n.toString),
          ("kind", toJson "type_reference")]
        pending := pending.push dep
      for dep in bodyRefs do
        edges := edges.push <| Json.mkObj [
          ("source", toJson dep.toString), ("target", toJson n.toString),
          ("kind", toJson (if prop then "proof_reference" else "definition_reference"))]
        pending := pending.push dep
      if edges.size > 200000 then throwError "Pharos dependency export exceeded 200000 references"
    pure <| Json.mkObj [
      ("schema_version", toJson schemaVersion), ("root", toJson rootName.toString),
      ("complete", toJson true),
      ("scope", toJson (if schemaVersion == 3 then
        "owned_source_closure_with_external_boundary" else
        "current_source_closure_with_imported_boundary")),
      ("loaded_artifacts", toJson loadedArtifacts),
      ("imports", Json.arr imports), ("nodes", Json.arr nodes), ("edges", Json.arr edges)]
  liftIO do
    if let some path ← IO.getEnv "PHAROS_EXPORT_FILE" then
      let out ← IO.FS.Handle.mk path .append
      let .obj fields := payload | throw <| IO.userError "invalid dependency payload"
      out.putStr "{"
      let mut first := true
      for (key, value) in fields.toList do
        unless first do out.putStr ","
        first := false
        out.putStr ((toJson key).compress ++ ":")
        if let .arr items := value then
          out.putStr "["
          for i in [:items.size] do
            if i > 0 then out.putStr ","
            out.putStr items[i]!.compress
          out.putStr "]"
        else out.putStr value.compress
      out.putStr "}"
      IO.println "PHAROS_DEPENDENCY_FILE_V1"
    else
      IO.println ("PHAROS_DEPENDENCIES_V1:" ++ payload.compress)
  unless mode.getString == "declaration" do
    let id := mkIdent root.getId
    elabCommand (← `(#print axioms $id))

end PharosDependencyExportV1
